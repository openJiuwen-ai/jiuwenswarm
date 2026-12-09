# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JW-87: Web 文件 API 不依赖 profile 迁移兼容链也能服务 ``agent/...`` 请求。"""

from __future__ import annotations

import shutil
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import pytest

from jiuwenswarm.channels.web import app_web
from jiuwenswarm.channels.web.app_web import (
    _SpaStaticHandler,
    _canonicalize_legacy_path,
)
from jiuwenswarm.common import paths as common_paths


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("agent/sessions/sess_demo", "profile/agent/sessions/sess_demo"),
        ("agent\\workspace\\todo\\s1", "profile/agent/workspace/todo/s1"),
        ("agent", "profile/agent"),
        # agent/.logs 改写到日志收敛正位置 logs/agent（与 _effective_logs_dir
        # 的无链落点一致）；跟随实际落点的行为单独覆盖在
        # test_canonicalize_legacy_log_path_follows_effective_logs_dir。
        ("./agent/.logs/ws-dev.log", "logs/agent/ws-dev.log"),
        # 其余迁移过的老根目录同样改写
        ("workspace/report.md", "profile/report.md"),
        ("application_plugins/plugin.json", "profile/application_plugins/plugin.json"),
        (".agent_teams/t1/team.json", "profile/.agent_teams/t1/team.json"),
        (".agent_history/h1", "profile/.agent_history/h1"),
        ("config/runtime_state/task.json", "profile/runtime_state/task.json"),
        ("logs/logs/core.log", "logs/core/core.log"),
        # 非老前缀、绝对路径、含 .. 的路径原样保留
        ("profile/agent/workspace", "profile/agent/workspace"),
        ("logs/agent/a.log", "logs/agent/a.log"),
        ("agent/../logs/agent/x.log", "agent/../logs/agent/x.log"),
        ("../agent/sessions", "../agent/sessions"),
        (r"D:\data\agent\sessions", r"D:\data\agent\sessions"),
        ("/var/log/agent", "/var/log/agent"),
    ],
)
def test_canonicalize_legacy_path(raw: str, expected: str) -> None:
    assert _canonicalize_legacy_path(raw) == expected


def test_canonicalize_legacy_log_path_follows_effective_logs_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """agent/.logs 改写跟随 _effective_logs_dir 的实际落点。

    兼容链建不出来、日志只留在 profile/agent/.logs 时，改写目标必须落到
    有数据的那一侧，否则文件 API 读不到日志（logs_root 同源，见
    test_legacy_agent_file_api_works_without_compat_link）。
    """
    # 数据根与进程默认（tests/conftest.py 的隔离 JIUWENSWARM_DATA_DIR）无关
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))

    # 链建不出来：数据只在 profile/agent/.logs，logs/agent 为空 → 用 .logs
    dot_logs = tmp_path / "profile" / "agent" / ".logs"
    dot_logs.mkdir(parents=True)
    (dot_logs / "ws-dev.log").write_text("log", encoding="utf-8")
    assert (
        _canonicalize_legacy_path("agent/.logs/ws-dev.log", tmp_path)
        == "profile/agent/.logs/ws-dev.log"
    )

    # 数据只在 logs/agent → 用新桶
    shutil.rmtree(dot_logs)
    bucket = tmp_path / "logs" / "agent"
    bucket.mkdir(parents=True)
    (bucket / "ws-dev.log").write_text("log", encoding="utf-8")
    assert (
        _canonicalize_legacy_path("agent/.logs/ws-dev.log", tmp_path)
        == "logs/agent/ws-dev.log"
    )


def test_canonicalize_legacy_log_path_prefers_startup_logs_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """传入 logs_root 时改写落点与其同源，不受请求期链状态变化影响。

    main() 启动期固化的 logs_root 同时是文件 API 白名单根；启动后
    gateway/worker 进程执行日志吸收迁移，链状态变化会让请求期
    _effective_logs_dir() 与启动期取值分叉——改写若跟随请求期值就会跳出
    白名单根（403 回归）。调用方传入 logs_root 后必须优先采用。
    """
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))

    # 启动期：链建不出来、数据在 profile/agent/.logs → logs_root 固化到 .logs
    dot_logs = tmp_path / "profile" / "agent" / ".logs"
    dot_logs.mkdir(parents=True)
    (dot_logs / "ws-dev.log").write_text("log", encoding="utf-8")
    startup_logs_root = dot_logs.resolve()

    # 请求期：另一个进程完成迁移，.logs 变为指回新桶的链 → 请求期
    # _effective_logs_dir() 现在会返回 logs/agent（与启动期取值分叉）
    bucket = tmp_path / "logs" / "agent"
    bucket.mkdir(parents=True)
    (bucket / "ws-dev.log").write_text("log", encoding="utf-8")
    (dot_logs / "ws-dev.log").unlink()

    def _migrated_effective_logs_dir():
        return bucket  # 模拟迁移完成后的请求期取值

    monkeypatch.setattr(
        app_web, "_effective_logs_dir", _migrated_effective_logs_dir
    )

    # 未传 logs_root（独立调用场景）→ 仍跟随请求期实际落点
    assert (
        _canonicalize_legacy_path("agent/.logs/ws-dev.log", tmp_path)
        == "logs/agent/ws-dev.log"
    )

    # 传入启动期 logs_root（handler 请求路径）→ 与白名单根同源，不受分叉影响
    assert (
        _canonicalize_legacy_path(
            "agent/.logs/ws-dev.log", tmp_path, startup_logs_root
        )
        == "profile/agent/.logs/ws-dev.log"
    )


@pytest.fixture()
def _web_server(tmp_path: Path):
    """没有 <root>/agent 兼容链，只有 profile/agent 真实目录。"""
    agent_root = (tmp_path / "profile" / "agent").resolve()
    (agent_root / "sessions" / "sess_demo").mkdir(parents=True)
    (agent_root / "sessions" / "sess_demo" / "history.json").write_text("[]", encoding="utf-8")
    (agent_root / "workspace" / "todo" / "sess_demo").mkdir(parents=True)
    (agent_root / "workspace" / "todo" / "sess_demo" / "todo.json").write_text(
        "[]", encoding="utf-8"
    )
    (agent_root / "workspace" / "agent-data.json").write_text(
        '{"agents": []}', encoding="utf-8"
    )
    # 日志兼容链也建不出来时，setup_logger 直接写 profile/agent/.logs；
    # 日志吸收迁移的正位置是 logs/agent——两处都可能留有数据
    (agent_root / ".logs").mkdir(parents=True)
    (agent_root / ".logs" / "ws-dev.log").write_text("ws dev log\n", encoding="utf-8")
    (tmp_path / "logs" / "agent").mkdir(parents=True)
    (tmp_path / "logs" / "agent" / "ws-dev.log").write_text("ws dev log\n", encoding="utf-8")
    # 沙箱之外的敏感文件：路径穿越不应读到
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")

    class Handler(_SpaStaticHandler):
        project_root = tmp_path
        workspace_root = agent_root
        agent_teams_root = tmp_path / "agent-teams"
        # 与 main() 同源：logs_root = _effective_logs_dir().resolve()。
        # 本场景无链、两边都有数据 → 取新桶 logs/agent
        logs_root = tmp_path / "logs" / "agent"
        auto_harness_root = tmp_path / "auto-harness"
        organizations_root = tmp_path / ".organizations"
        projectless_tasks_root = tmp_path / "tasks"
        api_target = ""
        ws_target = ""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def _get(port: int, path: str) -> tuple[int, str]:
    connection = HTTPConnection("127.0.0.1", port)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read().decode("utf-8", "replace")
    finally:
        connection.close()


def test_legacy_agent_file_api_works_without_compat_link(_web_server: int) -> None:
    status, body = _get(
        _web_server, f"/file-api/list-files?dir={quote('agent/sessions/sess_demo')}"
    )
    assert status == 200
    assert "history.json" in body

    status, body = _get(
        _web_server,
        f"/file-api/list-files?dir={quote('agent/workspace/todo/sess_demo')}",
    )
    assert status == 200
    assert "todo.json" in body

    status, body = _get(
        _web_server,
        f"/file-api/file-content?path={quote('agent/workspace/agent-data.json')}",
    )
    assert status == 200
    assert '{"agents": []}' in body

    status, body = _get(
        _web_server,
        f"/file-api/file-content?path={quote('agent/.logs/ws-dev.log')}&tail_bytes=65536",
    )
    assert status == 200
    assert "ws dev log" in body


def test_legacy_agent_path_cannot_escape_with_dotdot(_web_server: int) -> None:
    """``..`` 逃逸在路径解析阶段就被拒绝。

    合并 develop 的路径穿越加固后，``_resolve_project_path`` 内部发现落点跳出
    ``project_root`` 即抛 ``forbidden_path``；由于 ``_BadRequestError`` 是
    ``ValueError`` 子类，会被同一函数的兜底分支规整为 ``invalid_path``，最终由
    ``_BadRequestError`` 统一映射为 400（原先由调用方白名单判定给出 403）。
    无论哪种状态码，响应里都不会带出文件内容。
    """
    status, body = _get(
        _web_server,
        f"/file-api/file-content?path={quote('agent/../../secret.txt')}",
    )
    assert status == 400
    assert "invalid_path" in body


def test_real_legacy_agent_dir_is_not_silently_rewritten(
    _web_server: int, tmp_path: Path
) -> None:
    """迁移未完成/新旧版本并存：<root>/agent 是真实目录时保持 develop 原行为。

    此时 profile/agent 未必有完整数据，改写过去会静默读到另一棵树；兼容链
    也不会遮蔽真实目录，因此按原路径解析（不在白名单根下 → 403，与 develop
    一致），而不是悄悄给出 profile 里的内容。
    """
    legacy_file = tmp_path / "agent" / "workspace" / "legacy.txt"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_text("from legacy tree", encoding="utf-8")

    status, body = _get(
        _web_server,
        f"/file-api/list-files?dir={quote('agent/workspace')}",
    )
    assert status == 403
    assert "legacy.txt" not in body

    # 老根是真实目录时整棵老树都不改写：profile 树中的内容不能借老路径泄漏出来
    status, body = _get(
        _web_server,
        f"/file-api/file-content?path={quote('agent/workspace/agent-data.json')}",
    )
    assert status == 403
    assert '{"agents": []}' not in body


def test_dotdot_path_is_not_rewritten(_web_server: int) -> None:
    # 含 .. 的老前缀路径按原样解析：不能改写进另一棵树造成落点变化
    status, _ = _get(
        _web_server,
        f"/file-api/file-content?path={quote('agent/../logs/agent/no.log')}",
    )
    assert status == 404


def test_legacy_log_request_survives_post_startup_log_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """web 先于 agent 主进程的日志吸收迁移启动时，日志请求不得 403。

    桌面端现实时序：web 进程先拉起，此时 ``profile/agent/.logs`` 有老数据、
    ``logs/agent`` 还没有 → 启动期快照固化在 ``.logs``；随后 agent 主进程
    把数据吸收进 ``logs/agent`` 并把 ``.logs`` 换成兼容链。此后
    ``agent/.logs`` 请求改写落点 resolve 穿链落到新桶——白名单只认快照
    字面会把这个时序窗口内的日志请求全部拒成 403（Issue #7394 症状重现，
    直到 web 进程重启）。白名单必须覆盖快照与两个候选落点。
    """
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))

    # 启动期：链建不出来、数据只在 profile/agent/.logs → 快照固化在 .logs
    dot_logs = tmp_path / "profile" / "agent" / ".logs"
    dot_logs.mkdir(parents=True)
    (dot_logs / "ws-dev.log").write_text("ws dev log\n", encoding="utf-8")
    startup_logs_root = app_web._effective_logs_dir().resolve()
    assert startup_logs_root == dot_logs.resolve()

    # agent 主进程随后执行日志吸收迁移：老数据搬空，老位置换成指回新桶的
    # 兼容链（POSIX 符号链接 / Windows 无软链特权时目录联接，与真实迁移同构）
    (dot_logs / "ws-dev.log").unlink()
    dot_logs.rmdir()
    common_paths._ensure_log_compat_symlinks(tmp_path)
    assert app_web.is_compat_link(dot_logs)

    # 迁移后新桶里有数据（链落点侧）
    (tmp_path / "logs" / "agent" / "ws-dev.log").write_text(
        "ws dev log\n", encoding="utf-8"
    )

    class Handler(_SpaStaticHandler):
        project_root = tmp_path
        workspace_root = (tmp_path / "profile" / "agent").resolve()
        agent_teams_root = tmp_path / "agent-teams"
        # main() 启动期固化的快照：迁移完成后不重算
        logs_root = startup_logs_root
        auto_harness_root = tmp_path / "auto-harness"
        organizations_root = tmp_path / ".organizations"
        projectless_tasks_root = tmp_path / "tasks"
        api_target = ""
        ws_target = ""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        status, body = _get(
            server.server_port,
            f"/file-api/file-content?path={quote('agent/.logs/ws-dev.log')}"
            "&tail_bytes=65536",
        )
        assert status == 200
        assert "ws dev log" in body
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        for link in (
            dot_logs,
            tmp_path / "profile" / "agent" / "process_cli_logs",
            tmp_path / "logs" / "logs",
        ):
            if common_paths._is_migration_link(link):
                common_paths._remove_compat_link(link)


def test_canonicalize_legacy_log_path_falls_back_when_startup_logs_root_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """快照目录被启动后的迁移搬空且链建不出来时，改写按实际落点回退。

    日志吸收迁移把 ``.logs`` 搬空、兼容链建不出来（Windows 无软链特权且
    junction 失败）时，固化的 logs_root 指向不存在的目录——改写落点若
    继续按快照字面会一直读到不存在的路径；此时回退请求期
    ``_effective_logs_dir()``（数据已进 ``logs/agent`` 新桶，白名单对新桶
    放行）。
    """
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))

    # 启动期快照：数据在 .logs → logs_root 固化在 .logs 一侧
    dot_logs = tmp_path / "profile" / "agent" / ".logs"
    dot_logs.mkdir(parents=True)
    (dot_logs / "ws-dev.log").write_text("log", encoding="utf-8")
    startup_logs_root = dot_logs.resolve()

    # 快照有效（.logs 仍是真实目录）→ 改写落点与快照同源
    assert (
        _canonicalize_legacy_path(
            "agent/.logs/ws-dev.log", tmp_path, startup_logs_root
        )
        == "profile/agent/.logs/ws-dev.log"
    )

    # 启动后迁移把数据搬进新桶、链建不出来（.logs 目录消失）
    (dot_logs / "ws-dev.log").unlink()
    dot_logs.rmdir()
    bucket = tmp_path / "logs" / "agent"
    bucket.mkdir(parents=True)
    (bucket / "ws-dev.log").write_text("log", encoding="utf-8")

    assert (
        _canonicalize_legacy_path(
            "agent/.logs/ws-dev.log", tmp_path, startup_logs_root
        )
        == "logs/agent/ws-dev.log"
    )


def test_log_bucket_direct_read_allowed_and_core_logs_stay_forbidden(
    _web_server: int, tmp_path: Path
) -> None:
    """白名单日志根扩到候选落点，但不放开整个 logs 桶。

    ``logs/agent`` 是日志面板合法落点之一（web 先启动固化 ``.logs`` 快照
    时，``agent/.logs`` 请求 resolve 穿链落到这里）；``logs/core`` 是
    openjiuwen core 组件日志，日志面板不请求它，白名单不得随候选扩容放开。
    """
    status, body = _get(
        _web_server,
        f"/file-api/file-content?path={quote('logs/agent/ws-dev.log')}&tail_bytes=65536",
    )
    assert status == 200
    assert "ws dev log" in body

    core_log = tmp_path / "logs" / "core" / "jiuwen.log"
    core_log.parent.mkdir(parents=True, exist_ok=True)
    core_log.write_text("core log", encoding="utf-8")
    status, _ = _get(
        _web_server,
        f"/file-api/file-content?path={quote('logs/core/jiuwen.log')}&tail_bytes=65536",
    )
    assert status == 403


def test_legacy_data_layout_skips_profile_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """JIUWENSWARM_DATA_LAYOUT=legacy：老路径就是最终路径，不做 profile 改写。

    合并 develop 的 legacy 布局开关后，web 可能先于 agent 创建 ``<root>/agent``。
    此时若仍走改写表，``agent/...`` 会被映射到 ``<root>/profile/agent/...``，
    跳出 legacy 模式的 workspace_root（``<root>/agent``），文件 API 从 develop
    原行为的 404 变成 403。legacy 模式没有 profile 迁移，老路径必须原样解析。
    """
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("JIUWENSWARM_DATA_LAYOUT", "legacy")

    class LegacyHandler(_SpaStaticHandler):
        project_root = tmp_path
        workspace_root = (tmp_path / "agent").resolve()
        agent_teams_root = (tmp_path / ".agent_teams").resolve()
        logs_root = (tmp_path / "agent" / ".logs").resolve()
        auto_harness_root = tmp_path / "auto-harness"
        organizations_root = tmp_path / ".organizations"
        projectless_tasks_root = tmp_path / "tasks"
        api_target = ""
        ws_target = ""

    handler = object.__new__(LegacyHandler)
    resolved = handler._resolve_project_path("agent/workspace/agent-data.json")
    assert resolved == (tmp_path / "agent" / "workspace" / "agent-data.json").resolve()
    assert LegacyHandler._is_path_under_allowed_root(resolved)
