# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Gateway 用户业务适配器层（``server/runtime/gateway_adapter``）单元测试。

覆盖 Phase 1-3 引入的全部适配器契约，按适配器域组织：
- ``SessionAdapter``：session.list 通道分流投影 / get_metadata / pin / color_set / preview；
- ``WorkspaceFileAdapter``：media/document 落盘、path 选择、url 导入、IM 附件落盘；
- ``MemoryAdapter`` / ``ProjectAdapter`` / ``HarmonyOSAdapter``：注入目录执行与错误映射；
- ``AdapterRegistry`` / ``GatewayAdapter`` 协议底座：注册、覆盖、错误编码、参数解析。
"""
from __future__ import annotations

import base64
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_gateway.common.work_mode import DEFAULT_WEB_WORK_MODE
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.gateway_adapter import (
    AdapterRegistry,
    ConfigAdapter,
    HarmonyOSAdapter,
    MemoryAdapter,
    ProjectAdapter,
    SessionAdapter,
    WorkspaceFileAdapter,
)
from jiuwenswarm.server.runtime.gateway_adapter.base import (
    build_error_response,
    parse_int_param,
)
from jiuwenswarm.server.runtime.harmonyos.harmonyos_project import (
    HarmonyOSProjectError,
)


@pytest.fixture(autouse=True)
def register_config_dependencies(monkeypatch):
    from jiuwenswarm.common import external_providers
    from jiuwenswarm.server.runtime.a2ui import integration

    monkeypatch.setitem(external_providers._providers, "a2ui", integration)


def _request(
    method: ReqMethod,
    params: dict | None = None,
    *,
    channel_id: str = "web",
    user_id: str | None = None,
) -> AgentRequest:
    return AgentRequest(
        request_id="req-1",
        channel_id=channel_id,
        session_id="current-session",
        req_method=method,
        params=params or {},
        user_id=user_id,
    )


_TEAM_SESSION = {
    "session_id": "sess-team-1",
    "mode": "team",
    "team_name": "dev-team-swarm_sess-team-1",
    "agent_group_name": "technical-proposal-review",
    "title": "team task",
    "work_mode": "code",
    "delivery_context": {"channel_id": "internal"},
    "channel_id": "web",
    "channel_metadata": {"git_branch": "main"},
}


@pytest.mark.asyncio
async def test_workspace_upload_chunks_stay_in_injected_user_dir(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Large AgentOS uploads are routed as bounded E2A chunks, not Gateway files."""
    from jiuwenswarm.server.runtime.gateway_adapter import (
        workspace_file_adapter as module,
    )

    monkeypatch.setattr(module, "get_user_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(module, "is_path_within_user_dirs", lambda path: Path(path).is_relative_to(tmp_path))
    adapter = WorkspaceFileAdapter()
    first = await adapter.handle(
        _request(
            ReqMethod.FILE_UPLOAD_CHUNK,
            {
                "upload_id": "u1",
                "target_rel_path": "agent/sessions/s1/uploads/report.bin",
                "data": base64.b64encode(b"first-").decode("ascii"),
                "final": False,
            },
            user_id="ignored-for-directory-selection",
        )
    )
    assert first.ok is True
    actual_path = first.payload["path"]
    second = await adapter.handle(
        _request(
            ReqMethod.FILE_UPLOAD_CHUNK,
            {
                "upload_id": "u1",
                "target_rel_path": "agent/sessions/s1/uploads/report.bin",
                "resolved_path": actual_path,
                "data": base64.b64encode(b"second").decode("ascii"),
                "final": True,
            },
        )
    )
    assert second.ok is True
    assert Path(actual_path).read_bytes() == b"first-second"


@pytest.mark.asyncio
async def test_upload_chunk_concurrent_same_name_does_not_clobber(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """并发同 target_rel_path 首块必须各自占用唯一文件（独占创建）。

    重建 A1g 删除的 test_persist_media_locally_concurrent_same_name_
    does_not_clobber 并发守护：E2A 分块路径首块的 check-then-write 竞态
    （unique_upload_path 后非原子 open）回归时本测试必须失败。
    """
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from jiuwenswarm.server.runtime.gateway_adapter import (
        workspace_file_adapter as module,
    )

    monkeypatch.setattr(module, "get_user_workspace_dir", lambda: tmp_path.resolve())
    monkeypatch.setattr(
        module,
        "is_path_within_user_dirs",
        lambda path: Path(path).is_relative_to(tmp_path.resolve()),
    )
    adapter = WorkspaceFileAdapter()

    def _first_chunk(index: int):
        return asyncio.run(
            adapter.handle(
                _request(
                    ReqMethod.FILE_UPLOAD_CHUNK,
                    {
                        "upload_id": f"u-{index}",
                        "target_rel_path": "agent/sessions/s1/uploads/report.bin",
                        "data": base64.b64encode(f"chunk-{index}".encode()).decode("ascii"),
                        "final": True,
                    },
                )
            )
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(_first_chunk, range(16)))

    assert all(resp.ok for resp in responses), [
        resp.payload for resp in responses if not resp.ok
    ]
    paths = [Path(resp.payload["path"]) for resp in responses]
    assert len(set(paths)) == 16
    assert {path.read_bytes() for path in paths} == {
        f"chunk-{index}".encode() for index in range(16)
    }


@pytest.mark.asyncio
async def test_im_file_persist_concurrent_same_name_does_not_clobber(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """并发同名 IM 附件必须各自占用唯一文件（独占创建，不静默覆盖）。"""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter.get_agent_workspace_dir",
        lambda: tmp_path,
    )
    adapter = WorkspaceFileAdapter()

    def _persist(index: int):
        data = f"content-{index}".encode()
        return asyncio.run(
            adapter.handle(
                _request(
                    ReqMethod.IM_FILE_PERSIST,
                    {
                        "platform": "feishu",
                        "category": "files",
                        "filename": "report.txt",
                        "data": base64.b64encode(data).decode("ascii"),
                    },
                )
            )
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(_persist, range(16)))

    assert all(resp.ok for resp in responses)
    paths = [Path(resp.payload["path"]) for resp in responses]
    assert len(set(paths)) == 16
    assert {path.read_bytes() for path in paths} == {
        f"content-{index}".encode() for index in range(16)
    }


_TRAVERSAL_FILENAMES = [
    "../../../../home/devuser/.ssh/authorized_keys",  # issue 原文示例
    "../../escaped.txt",
    "/tmp/issue-7615-abs.txt",
    "C:\\Windows\\Temp\\evil.exe",
    "..\\..\\escaped2.txt",
    "\\\\attacker\\share\\evil.txt",
    "evil\x00.txt",
    "..",
    "C:x",  # Windows 盘符相对路径：相对 C 盘当前目录解析
]


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", _TRAVERSAL_FILENAMES)
async def test_im_file_persist_rejects_filename_with_directory_parts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
) -> None:
    """外部 IM 附件名只允许单段 basename：带目录段必须 400，且不留下任何落盘文件。

    ``atomic_write_unique`` 会 ``mkdir(parents=True)``，所以越界名一旦被接受就会
    稳定创建下载目录之外的父目录与文件（issue #7615）。
    """
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter.get_agent_workspace_dir",
        lambda: tmp_path,
    )
    adapter = WorkspaceFileAdapter()

    resp = await adapter.handle(
        _request(
            ReqMethod.IM_FILE_PERSIST,
            {
                "platform": "feishu",
                "category": "x",
                "filename": filename,
                "data": base64.b64encode(b"ATTACKER").decode("ascii"),
            },
        )
    )

    assert resp.ok is False
    assert resp.payload["code"] == "BAD_REQUEST"
    # 校验发生在任何写盘之前：注入 workspace 与其父目录都不该出现新文件。
    assert list(tmp_path.rglob("*")) == []
    assert not (tmp_path.parent / "home").exists()
    assert not (tmp_path.parent / "Windows").exists()


@pytest.mark.asyncio
async def test_im_file_persist_still_accepts_plain_basenames(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """普通文件名（空格/中文/大写扩展名）不受新校验影响，仍落在下载目录内。"""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter.get_agent_workspace_dir",
        lambda: tmp_path,
    )
    adapter = WorkspaceFileAdapter()
    base_dir = tmp_path / "feishu_files" / "downloads" / "files"

    for filename in (
        "report.txt", "季度 报告.pdf", "image copy.PNG",
        # 名字里含点、或接近保留名，但都不在名单内，必须仍然可用
        "final.version", "null.txt", "COM10.txt",
        # 收紧判定后仍不能误伤：多段扩展名、以点开头的名字
        "archive.tar.gz", "NULward.tar.gz", ".NUL", "数据.季度.pdf",
    ):
        resp = await adapter.handle(
            _request(
                ReqMethod.IM_FILE_PERSIST,
                {
                    "platform": "feishu",
                    "category": "files",
                    "filename": filename,
                    "data": base64.b64encode(b"payload").decode("ascii"),
                },
            )
        )
        assert resp.ok is True, (filename, resp.payload)
        written = Path(str(resp.payload["path"]))
        assert written.parent == base_dir
        assert written.name == filename
        assert written.read_bytes() == b"payload"


#: Windows 语义下不可用的名字（不逃逸，但落盘目标不是"这个文件"）
_WINDOWS_ONLY_UNSAFE_FILENAMES = [
    "CON",
    "nul.txt",
    "COM1.log",
    "LPT1",
    "aux.dat",
    # 多段扩展名：Win32 只取第一个点之前整段比对设备名，NUL.tar.gz 仍落到 NUL 设备
    "NUL.tar.gz",
    "nul.tar.bz2",
    "CON.tar.gz",
    "COM1.tar.gz",
    "NUL .txt",  # 该段尾部的空格同样被 Win32 剥掉 → NUL
    "CLOCK$.log",  # 仓内 projectless_workspace 的名单含 CLOCK$
    "report.",  # Win32 剥掉尾点 → 返回 name 与磁盘文件名不一致
    "...",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", _WINDOWS_ONLY_UNSAFE_FILENAMES)
async def test_im_file_persist_rejects_windows_unusable_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
) -> None:
    """保留设备名与末尾点必须拒绝：它们在 Windows 上不会落成这个名字的文件。

    ``NUL``/``CON``/``COM1`` 在 Win32 解析到设备；多段扩展名也一样，因为 Win32 只取
    第一个扩展点之前的整段（含被剥掉的尾部空格）去比对设备名，所以 ``NUL.tar.gz`` 与
    ``NUL .txt`` 都写到 NUL 设备上。``evil.`` 会被剥掉尾点，导致返回的 ``name`` 与
    磁盘真实文件名不一致。名单沿用 Gateway 的 ``safe_upload_filename``，判定更严，
    超出 COM1-9 的名字（``COM10``）仍可用。
    """
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter.get_agent_workspace_dir",
        lambda: tmp_path,
    )
    adapter = WorkspaceFileAdapter()

    resp = await adapter.handle(
        _request(
            ReqMethod.IM_FILE_PERSIST,
            {
                "platform": "feishu",
                "category": "x",
                "filename": filename,
                "data": base64.b64encode(b"ATTACKER").decode("ascii"),
            },
        )
    )

    assert resp.ok is False
    assert resp.payload["code"] == "BAD_REQUEST"
    assert list(tmp_path.rglob("*")) == []


#: Windows 上非法、或会改变 Win32 解析目标的名字
_WINDOWS_ILLEGAL_FILENAMES = [
    "report.txt:evil",  # 备用数据流：内容落到 report.txt 的隐藏 ADS，不是新文件
    "notes:foo:$DATA",
    "CON:evil",  # 设备名 + ADS
    "a<b.txt",
    "a>b.txt",
    "a|b.txt",
    "a?b.txt",
    "a*b.txt",
    "a\x01b.txt",  # 控制字符
    "a\x7fb.txt",  # DEL
]


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", _WINDOWS_ILLEGAL_FILENAMES)
async def test_im_file_persist_rejects_windows_illegal_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
) -> None:
    """拒绝 Windows 非法字符与备用数据流（ADS）写法。

    ``:`` 不是普通非法字符，它会改判 Win32 的解析目标：``report.txt:evil`` 把内容写进
    ``report.txt`` 的隐藏数据流（资源管理器看不见），返回的 ``path``/``name`` 就不再
    对应"下载目录里的单个文件"；``CON:evil`` 还会指到设备。字符表沿用仓内
    ``hub_install._WINDOWS_INVALID_CHARS``（外加 ``agent_gateway`` 同样拒掉的 ``\\x7f``）。
    """
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter.get_agent_workspace_dir",
        lambda: tmp_path,
    )
    adapter = WorkspaceFileAdapter()

    resp = await adapter.handle(
        _request(
            ReqMethod.IM_FILE_PERSIST,
            {
                "platform": "feishu",
                "category": "x",
                "filename": filename,
                "data": base64.b64encode(b"ATTACKER").decode("ascii"),
            },
        )
    )

    assert resp.ok is False
    assert resp.payload["code"] == "BAD_REQUEST"
    assert list(tmp_path.rglob("*")) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reference_only,current_content,expected_content",
    [
        (False, b"longer current original content", b"approved-content"),
        (True, b"longer current original content", b"longer current original content"),
        (True, b"x", b"x"),
        (True, b"", b""),
    ],
)
async def test_workspace_verified_download_revalidates_every_bounded_chunk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reference_only: bool,
    current_content: bytes,
    expected_content: bytes,
) -> None:
    from jiuwenswarm.agents.harness.common.tools.verified_download_assets import (
        VerifiedDownloadAssetOwner,
    )
    from jiuwenswarm.agents.harness.common.tools.web_file_download import (
        WebFileDownloadManager,
    )

    source = tmp_path / "approved report.txt"
    source.write_bytes(b"approved-content")
    owner = VerifiedDownloadAssetOwner(
        root=tmp_path / "assets",
        start_sweeper=False,
    )
    asset = owner.stage(
        source,
        file_name=source.name,
        expires_at=0 if reference_only else 10_000_000_000,
        reference_only=reference_only,
    )
    manager = WebFileDownloadManager("s" * 32, asset_owner=owner)
    monkeypatch.setattr(WebFileDownloadManager, "_instance", manager)
    token = manager.generate_verified_asset_token(
        asset,
        file_name=source.name,
        session_id="current-session",
    )
    adapter = WorkspaceFileAdapter()
    source.write_bytes(current_content)

    first = await adapter.handle(
        _request(
            ReqMethod.FILE_DOWNLOAD_VERIFIED_CHUNK,
            {"token": token, "offset": 0, "limit": 8},
        )
    )
    assert first.ok is True
    assert base64.b64decode(first.payload["data_base64"]) == expected_content[:8]
    assert first.payload["name"] == source.name
    assert first.payload["size"] == len(expected_content)
    tail = await adapter.handle(_request(
        ReqMethod.FILE_DOWNLOAD_VERIFIED_CHUNK,
        {"token": token, "offset": max(0, len(expected_content) - 3), "limit": 8},
    ))
    assert tail.ok
    assert base64.b64decode(tail.payload["data_base64"]) == expected_content[-3:]
    assert tail.payload["eof"] is True
    past_end = await adapter.handle(_request(
        ReqMethod.FILE_DOWNLOAD_VERIFIED_CHUNK,
        {"token": token, "offset": len(expected_content) + 1, "limit": 8},
    ))
    assert not past_end.ok
    assert past_end.payload["code"] == "BAD_REQUEST"

    owner.revoke(asset)
    rejected = await adapter.handle(
        _request(
            ReqMethod.FILE_DOWNLOAD_VERIFIED_CHUNK,
            {"token": token, "offset": 8, "limit": 8},
        )
    )
    assert rejected.ok is False
    assert rejected.payload["code"] == "FORBIDDEN"
    assert source.read_bytes() == current_content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("offset", "limit"),
    [(-1, 1), (0, 0), (0, 512 * 1024 + 1)],
)
async def test_workspace_verified_download_rejects_unbounded_ranges(
    offset: int,
    limit: int,
) -> None:
    response = await WorkspaceFileAdapter().handle(
        _request(
            ReqMethod.FILE_DOWNLOAD_VERIFIED_CHUNK,
            {"token": "opaque", "offset": offset, "limit": limit},
        )
    )

    assert response.ok is False
    assert response.payload["code"] == "BAD_REQUEST"


@pytest.fixture
def patched_sessions(monkeypatch: pytest.MonkeyPatch):
    """替换 SessionAdapter 依赖的 get_all_sessions_metadata。"""

    def _patch(sessions, total):
        monkeypatch.setattr(
            "jiuwenswarm.server.control.repositories.session_repository.get_all_sessions_metadata",
            lambda limit=20, offset=0: (sessions, total),
        )
        return sessions, total

    return _patch


# ── SessionAdapter ───────────────────────────────────────────────────────────


class TestSessionAdapter:
    @pytest.fixture(autouse=True)
    def checkpoint_store(self, monkeypatch):
        """Session cleanup owns its checkpoint state, including the real release hook."""
        from openjiuwen.core.session.checkpointer import CheckpointerFactory
        from openjiuwen.core.session.checkpointer.inmemory import InMemoryCheckpointer

        monkeypatch.setattr(CheckpointerFactory, "_default_checkpointer", InMemoryCheckpointer())

    async def test_history_list_turns_is_handled_as_session_rpc(self, monkeypatch) -> None:
        from jiuwenswarm.agents.harness.common import session_ops_service

        monkeypatch.setattr(
            session_ops_service,
            "list_session_turns",
            lambda *, session_id: {"session_id": session_id, "turns": [{"index": 1}]},
        )

        response = await SessionAdapter().handle(
            _request(ReqMethod.HISTORY_LIST_TURNS, {"session_id": "session-1"}, channel_id="tui")
        )

        assert response.ok is True
        assert response.payload == {"session_id": "session-1", "turns": [{"index": 1}]}

    async def test_restore_files_is_handled_as_session_rpc(self, monkeypatch) -> None:
        from jiuwenswarm.agents.harness.common import session_ops_service

        captured: dict[str, object] = {}

        def _restore(*, session_id: str, turn_index: int) -> dict[str, object]:
            captured.update(session_id=session_id, turn_index=turn_index)
            return {"restored_files": ["report.txt"]}

        monkeypatch.setattr(session_ops_service, "restore_session_files", _restore)

        response = await SessionAdapter().handle(
            _request(
                ReqMethod.SESSION_RESTORE_FILES,
                {"session_id": "session-1", "turn_index": "2"},
                channel_id="tui",
            )
        )

        assert response.ok is True
        assert response.payload == {"restored_files": ["report.txt"]}
        assert captured == {"session_id": "session-1", "turn_index": 2}

    async def test_web_channel_projects_session_info(self, patched_sessions) -> None:
        patched_sessions([_TEAM_SESSION], 1)
        adapter = SessionAdapter()
        resp = await adapter.handle(_request(ReqMethod.SESSION_LIST, {"limit": 5, "offset": 1}))

        assert resp.ok is True
        payload = resp.payload
        assert payload["limit"] == 5
        assert payload["offset"] == 1
        assert payload["total"] == 1

        info = payload["sessions"][0]
        assert info["session_id"] == "sess-team-1"
        assert info["mode"] == "team"
        assert info["team_name"] == "dev-team-swarm_sess-team-1"
        assert info["agent_group_name"] == "technical-proposal-review"
        assert info["work_mode"] == "code"
        # 投影排除内部字段
        assert "delivery_context" not in info
        assert "channel_metadata" not in info

        # work_mode 缺失时兜底为 Web 默认模式（DEFAULT_WEB_WORK_MODE）
        session_no_wm = dict(_TEAM_SESSION)
        session_no_wm.pop("work_mode")
        patched_sessions([session_no_wm], 1)
        resp = await adapter.handle(_request(ReqMethod.SESSION_LIST))
        assert resp.ok is True
        assert resp.payload["sessions"][0]["work_mode"] == DEFAULT_WEB_WORK_MODE

    async def test_tui_channel_keeps_raw_metadata(self, patched_sessions) -> None:
        patched_sessions([_TEAM_SESSION], 1)
        resp = await SessionAdapter().handle(
            _request(ReqMethod.SESSION_LIST, channel_id="tui")
        )

        assert resp.ok is True
        # TUI 消费原始 metadata（channel_id / channel_metadata 等内部字段保留）
        raw = resp.payload["sessions"][0]
        assert raw["channel_id"] == "web"
        assert raw["channel_metadata"] == {"git_branch": "main"}

    async def test_failure_degrades_to_empty_list_tui_only(self, monkeypatch) -> None:
        """会话元数据读失败时按通道保持迁移前契约：

        - TUI：迁移前由 AgentServer handler 处理，降级为空列表；
        - Web：迁移前由 Gateway 本地 handler 处理，异常上抛返回 ok=False。
        """
        def _boom(limit=20, offset=0):
            raise RuntimeError("boom")

        monkeypatch.setattr(
            "jiuwenswarm.server.control.repositories.session_repository.get_all_sessions_metadata",
            _boom,
        )
        resp = await SessionAdapter().handle(
            _request(
                ReqMethod.SESSION_LIST,
                channel_id="tui",
                params={"limit": 50, "offset": 100},
            )
        )
        assert resp.ok is True
        assert resp.payload == {
            "sessions": [], "total": 0, "limit": 50, "offset": 100,
        }

        resp = await SessionAdapter().handle(_request(ReqMethod.SESSION_LIST))
        assert resp.ok is False
        assert resp.payload["code"] == "INTERNAL_ERROR"
        assert "boom" in resp.payload["error"]

    # -- Phase 2 扩展：metadata/pin/color/preview --

    async def test_get_metadata(self, monkeypatch) -> None:
        """session.get_metadata：OK 返回 metadata；不存在返回 NOT_FOUND（与 Web fallback 语义一致）。"""
        captured: dict[str, object] = {}

        def _read(sid, cache_bust=False, *, enable_writeback=True):
            captured["sid"] = sid
            captured["cache_bust"] = cache_bust
            captured["enable_writeback"] = enable_writeback
            return {"session_id": sid, "mode": "agent", "model": "m1"}

        async def _not_paused(_sid: str) -> bool:
            return False

        # GET_METADATA stays on SessionAdapter (live PAUSED OR into is_paused),
        # not session_repository — patch the adapter import.
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.session_adapter.get_session_metadata",
            _read,
        )
        monkeypatch.setattr(
            "jiuwenswarm.agents.harness.team.team_manager.is_team_session_paused",
            _not_paused,
        )
        resp = await SessionAdapter().handle(
            _request(ReqMethod.SESSION_GET_METADATA, {"session_id": "sess-1"})
        )
        assert resp.ok is True
        assert resp.payload["session_id"] == "sess-1"
        assert resp.payload["model"] == "m1"
        assert resp.payload["is_paused"] is False
        assert captured["cache_bust"] is True
        # Adapter path always uses default writeback; enable_writeback param is Front-only.
        assert captured["enable_writeback"] is True

        def _empty(sid, cache_bust=False, *, enable_writeback=True):
            return {}

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.session_adapter.get_session_metadata",
            _empty,
        )
        resp = await SessionAdapter().handle(
            _request(ReqMethod.SESSION_GET_METADATA, {"session_id": "missing"})
        )
        assert resp.ok is False
        assert resp.payload["code"] == "NOT_FOUND"

    async def test_pin_keeps_event_loop_responsive(self, monkeypatch) -> None:
        import asyncio
        import threading

        started = threading.Event()
        release = threading.Event()
        def slow_pin(sid, pinned):
            started.set()
            assert release.wait(3), "event loop could not release pin worker"
            return True, 1

        monkeypatch.setattr(
            "jiuwenswarm.server.control.repositories.session_repository.set_session_pinned",
            slow_pin,
        )
        task = asyncio.create_task(SessionAdapter().handle(
            _request(ReqMethod.SESSION_PIN, {"session_id": "sess-1", "pinned": True})
        ))
        try:
            async with asyncio.timeout(2):
                while not started.is_set():
                    await asyncio.sleep(0.01)
            assert not task.done()
        finally:
            release.set()
            response = await task
        assert response.ok is True

    async def test_pin(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "jiuwenswarm.server.control.repositories.session_repository.set_session_pinned",
            lambda sid, pinned: (True, 3),
        )
        resp = await SessionAdapter().handle(
            _request(ReqMethod.SESSION_PIN, {"session_id": "sess-1", "pinned": True})
        )
        assert resp.ok is True
        assert resp.payload == {"pinned": True, "pin_order": 3}

    async def test_pin_rejection_maps_to_forbidden(self, monkeypatch) -> None:
        """置顶被服务端拒绝时必须映射为 FORBIDDEN，而不是 INTERNAL_ERROR。

        走 ``SessionAdapter.handle`` 的真实分发（委托
        ``session_repository.handle_pin``），确认前端能按错误码展示专门提示，
        而不是退化成通用失败文案。
        """
        from jiuwenswarm.server.runtime.session.session_metadata import (
            SessionPinRejection,
        )

        def reject(sid, pinned):
            raise SessionPinRejection(
                "cron execution session without cron_id cannot be pinned"
            )

        monkeypatch.setattr(
            "jiuwenswarm.server.control.repositories.session_repository.set_session_pinned",
            reject,
        )
        resp = await SessionAdapter().handle(
            _request(ReqMethod.SESSION_PIN, {"session_id": "sess-1", "pinned": True})
        )
        assert resp.ok is False
        assert resp.payload["code"] == "FORBIDDEN"

    async def test_color_set(self, monkeypatch) -> None:
        """查询模式返回当前色值；非法色值拒绝（白名单与 TUI 一致）。"""
        monkeypatch.setattr(
            "jiuwenswarm.server.control.repositories.session_repository.get_session_metadata",
            lambda sid, cache_bust=False: {"accent_color": "blue"},
        )
        resp = await SessionAdapter().handle(
            _request(ReqMethod.SESSION_COLOR_SET, {"session_id": "sess-1"})
        )
        assert resp.ok is True
        assert resp.payload["accent_color"] == "blue"

        resp = await SessionAdapter().handle(
            _request(ReqMethod.SESSION_COLOR_SET, {"session_id": "sess-1", "color": "neon"})
        )
        assert resp.ok is False
        assert resp.payload["code"] == "BAD_REQUEST"
        assert "invalid color" in resp.payload["error"]

    async def test_preview_whitelist(self, monkeypatch) -> None:
        history = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "event_type": "chat.final", "content": "hi there"},
            {"role": "assistant", "event_type": "chat.delta", "content": "partial"},
            {"role": "assistant", "event_type": "chat.reasoning", "content": "think"},
            {"role": "member", "event_type": "team.message", "content": "team msg"},
        ]
        monkeypatch.setattr(
            "jiuwenswarm.server.control.repositories.session_repository.load_history_records",
            lambda sid: history,
        )
        resp = await SessionAdapter().handle(
            _request(ReqMethod.SESSION_PREVIEW, {"session_id": "sess-1", "count": 10})
        )
        assert resp.ok is True
        contents = [m["content"] for m in resp.payload["preview_messages"]]
        assert "hello" in contents
        assert "hi there" in contents
        assert "team msg" in contents
        assert "partial" not in contents
        assert "think" not in contents

    async def test_session_delete_team_offline_requires_runtime(self, monkeypatch) -> None:
        """Team Session 离线删除必须等待 Runtime 可用。

        本地共享目录 fallback 只返回 AGENT_UNAVAILABLE，不触发
        KVC 清理，也不删除存储。
        """
        evict_calls: list[dict] = []
        metadata_reads: list[bool] = []
        monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
            lambda sid, cache_bust=False: (
                metadata_reads.append(cache_bust) or {"mode": "team"}
            ),
        )
        monkeypatch.setattr(
            "openjiuwen.core.session.agent.create_agent_session",
            lambda **kwargs: evict_calls.append(kwargs),
        )
        resp = await SessionAdapter().handle(
            _request(ReqMethod.SESSION_DELETE, {"session_id": "sess-team-1"})
        )
        assert resp.ok is False
        assert resp.payload["code"] == "AGENT_UNAVAILABLE"
        assert evict_calls == []
        assert metadata_reads == [True]

    async def test_enterprise_offline_team_delete_purges_by_session(self, monkeypatch) -> None:
        purged: list[dict] = []
        monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
        monkeypatch.setenv("GATEWAY_DB_TYPE", "mysql")
        monkeypatch.setenv("GATEWAY_DB_HOST", "127.0.0.1")
        monkeypatch.setenv("GATEWAY_DB_PORT", "3306")
        monkeypatch.setenv("GATEWAY_DB_USER", "team")
        monkeypatch.setenv("GATEWAY_DB_PASSWORD", "team")
        monkeypatch.setenv("GATEWAY_DB_NAME", "team")
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
            lambda sid, cache_bust=False: {"mode": "team"},
        )
        monkeypatch.setattr(
            "jiuwenswarm.enterprise.team.session_cleanup.purge_team_for_deleted_session",
            lambda **kwargs: purged.append(kwargs),
        )
        resp = await SessionAdapter().handle(
            _request(
                ReqMethod.SESSION_DELETE,
                {"session_id": "sess-team-1", "user_id": "user-1"},
                user_id="user-1",
            )
        )
        assert resp.ok is False
        assert resp.payload["code"] == "AGENT_UNAVAILABLE"
        assert purged == [{
            "session_id": "sess-team-1",
            "owner_user_id": "user-1",
            "require_owner": True,
        }]

    async def test_session_delete_missing_offline_returns_runtime_result_without_evict(
        self, monkeypatch, tmp_path,
    ) -> None:
        """离线删除由维护型 Runtime 判定 NOT_FOUND，且不创建 KVC。"""
        from jiuwenswarm.runtime.session_delete import SessionDeleteResult

        evict_calls: list[dict] = []
        missing_dir = tmp_path / "sessions" / "missing"
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
            lambda sid, cache_bust=False: {"mode": "agent"},
        )
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.session_history.resolve_session_dir",
            lambda sid, sessions_root=None: (missing_dir, None),
        )
        monkeypatch.setattr(
            "openjiuwen.core.session.agent.create_agent_session",
            lambda **kwargs: evict_calls.append(kwargs),
        )
        async def _delete_offline_session(**_kwargs):
            return SessionDeleteResult.failure(
                "missing", code="NOT_FOUND", message="session not found"
            )

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.offline_session_cleanup.delete_offline_session",
            _delete_offline_session,
        )
        resp = await SessionAdapter().handle(
            _request(ReqMethod.SESSION_DELETE, {"session_id": "missing"})
        )
        assert resp.ok is False
        assert resp.payload["code"] == "NOT_FOUND"
        assert evict_calls == []

    @pytest.mark.parametrize("affinity_enabled", [False, True])
    @pytest.mark.parametrize("release_fails", [False, True])
    async def test_session_delete_offline_uses_runtime_without_kvc(
        self, monkeypatch, tmp_path, affinity_enabled, release_fails,
    ) -> None:
        """Offline delete never activates KVC, regardless of configured affinity."""
        from jiuwenswarm.runtime.session_delete import SessionDeleteResult

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.kv_cache.kv_cache_model_provider.is_kv_cache_affinity_enabled",
            lambda *_args, **_kwargs: affinity_enabled,
        )
        runtime = object()
        def get_runtime(*_args, **_kwargs):
            assert affinity_enabled, "OFF must not look up or create KVC runtime"
            return runtime
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.kv_cache.kv_cache_application_runtime.get_kv_cache_runtime",
            get_runtime,
        )
        evict_calls: list[dict] = []
        session_root = tmp_path / "sessions" / "sess-del"
        session_root.mkdir(parents=True)
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
            lambda sid, cache_bust=False: {"mode": "agent"},
        )
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.session_history.resolve_session_dir",
            lambda sid, sessions_root=None: (session_root, None),
        )

        class _Session:
            async def release(self):
                return True

            async def release_kvc(self):
                evict_calls.append(
                    {
                        "session_id": "sess-del",
                        "parent_session_id": "sess-del",
                    }
                )
                if release_fails:
                    raise RuntimeError("KVC unavailable")
                return True

        monkeypatch.setattr(
            "openjiuwen.core.session.agent.create_agent_session",
            lambda **_kwargs: _Session(),
        )
        calls: list[dict] = []

        async def _delete_offline_session(**kwargs):
            calls.append(kwargs)
            return SessionDeleteResult(
                ok=True,
                session_id=kwargs["session_id"],
                deleted=True,
            )

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.offline_session_cleanup.delete_offline_session",
            _delete_offline_session,
        )
        resp = await SessionAdapter().handle(
            _request(ReqMethod.SESSION_DELETE, {"session_id": "sess-del"})
        )
        assert resp.ok is True
        assert calls == [{"channel_id": "web", "session_id": "sess-del"}]
        assert evict_calls == []

    async def test_session_delete_offline_fallback_erases_mailbox_content(
        self, monkeypatch, tmp_path,
    ) -> None:
        from jiuwenswarm.server.runtime.gateway_adapter import session_adapter as module
        from jiuwenswarm.server.runtime.session.session_message_store import (
            SessionMessageStore,
        )

        session_root = tmp_path / "sessions" / "sess-del"
        session_root.mkdir(parents=True)
        mailbox = SessionMessageStore(tmp_path / "session_messages.sqlite3")
        record, _ = mailbox.enqueue(
            owner_scope_id="user-1",
            source_session_id="source-1",
            source_title_snapshot="Source",
            source_request_id="request-1",
            source_tool_call_id="call-1",
            idempotency_key="call-1",
            target_session_id="sess-del",
            content="sensitive content",
            hop_count=1,
        )
        monkeypatch.setattr(module, "get_agent_root_dir", lambda: tmp_path)
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
            lambda sid, cache_bust=False: {"mode": "agent"},
        )
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.session_history.resolve_session_dir",
            lambda sid, sessions_root=None: (session_root, None),
        )

        class _Session:
            async def release(self):
                return True

            async def release_kvc(self):
                return True

        monkeypatch.setattr(
            "openjiuwen.core.session.agent.create_agent_session",
            lambda **_kwargs: _Session(),
        )

        resp = await SessionAdapter().handle(
            _request(ReqMethod.SESSION_DELETE, {"session_id": "sess-del"})
        )

        assert resp.ok is True
        erased = mailbox.get(record.message_id)
        assert erased.status == "cancelled"
        assert erased.content == ""

    async def test_session_delete_succeeds_when_mailbox_cleanup_fails(
        self, monkeypatch, tmp_path,
    ) -> None:
        from jiuwenswarm.server.runtime.gateway_adapter import session_adapter as module
        from jiuwenswarm.server.runtime.session import session_message_store

        session_root = tmp_path / "sessions" / "sess-del"
        session_root.mkdir(parents=True)
        monkeypatch.setattr(module, "get_agent_root_dir", lambda: tmp_path)
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
            lambda sid, cache_bust=False: {"mode": "agent"},
        )
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.session_history.resolve_session_dir",
            lambda sid, sessions_root=None: (session_root, None),
        )

        class _Session:
            async def release(self):
                return True

            async def release_kvc(self):
                return True

        class _Mailbox:
            def __init__(self, _path):
                pass

            def exists(self):
                return True

            def cancel_pending_for_target(self, _target):
                raise RuntimeError("mailbox unavailable")

        monkeypatch.setattr(
            "openjiuwen.core.session.agent.create_agent_session",
            lambda **_kwargs: _Session(),
        )
        monkeypatch.setattr(session_message_store, "SessionMessageStore", _Mailbox)

        resp = await SessionAdapter().handle(
            _request(ReqMethod.SESSION_DELETE, {"session_id": "sess-del"})
        )

        assert resp.ok is True
        assert resp.payload == {"session_id": "sess-del"}
        assert not session_root.exists()



# ── WorkspaceFileAdapter ─────────────────────────────────────────────────────


class TestWorkspaceFileAdapter:
    def _adapter(self) -> WorkspaceFileAdapter:
        return WorkspaceFileAdapter()

    async def test_document_formats(self) -> None:
        resp = await self._adapter().handle(_request(ReqMethod.DOCUMENT_FORMATS, {}))
        assert resp.ok is True
        assert ".exe" in resp.payload["forbidden_formats"]

    async def test_media_persist_payload_subset(self, monkeypatch) -> None:
        def _fake_normalize(normalized, session_id):
            normalized["media_items"] = [{"type": "image", "path": "/tmp/a.png"}]
            normalized["content"] = "x"

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter.normalize_chat_media_attachments",
            _fake_normalize,
        )
        resp = await self._adapter().handle(
            _request(ReqMethod.MEDIA_PERSIST, {"content": "x", "media_items": []})
        )
        assert resp.ok is True
        assert resp.payload["media_items"][0]["path"] == "/tmp/a.png"
        assert resp.payload["content"] == "x"

    async def test_document_persist(self, monkeypatch) -> None:
        def _fake_persist(normalized, session_id):
            normalized["documents"] = [{"path": "/tmp/d.md"}]
            normalized["forbidden_formats"] = [".exe"]

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter.persist_and_parse_documents",
            _fake_persist,
        )
        resp = await self._adapter().handle(
            _request(ReqMethod.DOCUMENT_PERSIST, {"documents": []})
        )
        assert resp.ok is True
        assert resp.payload["documents"][0]["path"] == "/tmp/d.md"

    async def test_select_directory(self, monkeypatch, tmp_path) -> None:
        """D3 边界：initial_dir 越界拒绝；无 initial_dir 返回 UNSUPPORTED 引导手动输入。

        AgentOS/远程容器内无法弹系统目录选择器，空 initial_dir 不再把 workspace
        根当作"已选中"返回（避免前端默认选中 jiuwen workspace 直接建项目），
        而是返回 UNSUPPORTED 让前端回退到手动输入表单。
        """
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter.get_agent_workspace_dir",
            lambda: tmp_path,
        )
        outside = tmp_path.parent / "outside"
        resp = await self._adapter().handle(
            _request(ReqMethod.PATH_SELECT_DIRECTORY, {"initial_dir": str(outside)})
        )
        assert resp.ok is False
        assert resp.payload["code"] == "BAD_REQUEST"

        resp = await self._adapter().handle(_request(ReqMethod.PATH_SELECT_DIRECTORY, {}))
        assert resp.ok is False
        assert resp.payload["code"] == "UNSUPPORTED"

        (tmp_path / "sub").mkdir(parents=True)
        resp = await self._adapter().handle(
            _request(ReqMethod.PATH_SELECT_DIRECTORY, {"initial_dir": "sub"})
        )
        assert resp.ok is True
        assert resp.payload["cancelled"] is False
        assert str(tmp_path / "sub") in resp.payload["path"]

    async def test_select_files(self, monkeypatch, tmp_path) -> None:
        """文件枚举：隐藏文件排除；图片 base64 保持在 E2A 安全帧大小内。"""
        import base64 as _b64

        (tmp_path / "a.txt").write_text("a", encoding="utf-8")
        (tmp_path / ".hidden.txt").write_text("h", encoding="utf-8")
        (tmp_path / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\nfake-png")
        (tmp_path / "big.png").write_bytes(b"x" * (4 * 1024 * 1024 + 1))
        (tmp_path / "doc.md").write_text("# t", encoding="utf-8")
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter.get_agent_workspace_dir",
            lambda: tmp_path,
        )
        resp = await self._adapter().handle(_request(ReqMethod.PATH_SELECT_FILES, {}))
        assert resp.ok is True
        by_name = {f["filename"]: f for f in resp.payload["files"]}
        assert "a.txt" in by_name
        assert ".hidden.txt" not in by_name
        assert by_name["pic.png"]["kind"] == "image"
        assert by_name["pic.png"]["base64"] == _b64.b64encode(
            b"\x89PNG\r\n\x1a\nfake-png"
        ).decode("ascii")
        assert "base64" not in by_name["big.png"]  # 超过 4MB 不返回 base64
        assert by_name["doc.md"]["kind"] == "document"
        assert "base64" not in by_name["doc.md"]

    async def test_import_url_ok(self, monkeypatch, tmp_path) -> None:
        imported = {
            "url": "http://x/y.txt",
            "path": str(tmp_path / "y.txt"),
            "filename": "y.txt",
            "size": 3,
        }
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter._import_url_file",
            lambda item: {**item, **imported},
        )
        resp = await self._adapter().handle(
            _request(ReqMethod.FILE_IMPORT_URL, {"files": [{"url": "http://x/y.txt", "name": "y.txt"}]})
        )
        assert resp.ok is True
        assert resp.payload["files"][0]["path"] == str(tmp_path / "y.txt")

    async def test_import_url_rejects_local_url_and_path_traversal(self, monkeypatch, tmp_path) -> None:
        from jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter import _import_url_file

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter.get_agent_workspace_dir",
            lambda: tmp_path / "workspace",
        )
        outside = tmp_path / "outside.txt"
        outside.write_text("do-not-overwrite", encoding="utf-8")
        for item in (
            {"url": "file:///etc/passwd", "name": "local.txt"},
            {"url": "http://127.0.0.1/secret", "name": "private.txt"},
            {"url": "https://example.com/payload", "name": str(outside)},
            {"url": "https://example.com/payload", "name": "../../outside.txt"},
            {"url": "https://example.com/payload", "name": "..\\outside.txt"},
        ):
            with pytest.raises(ValueError):
                _import_url_file(item, overwrite=True)
        assert outside.read_text(encoding="utf-8") == "do-not-overwrite"
        assert not (tmp_path / "workspace").exists()

    async def test_import_url_rechecks_redirect_and_cleans_failed_download(self, monkeypatch, tmp_path) -> None:
        import socket
        import urllib.error
        from jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter import _import_url_file

        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 443))],
        )

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter.get_agent_workspace_dir",
            lambda: tmp_path / "workspace",
        )

        class Response:
            def __init__(self, url: str):
                self.url = url
                self.read_once = False

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, size: int):
                if self.read_once:
                    return b""
                self.read_once = True
                return b"partial"

        class Opener:
            def open(self, request, timeout):
                if "redirect" in request.full_url:
                    error = urllib.error.HTTPError(
                        request.full_url, 302, "redirect", {"Location": "file:///etc/passwd"}, None,
                    )
                    for handler in safe_handlers:
                        if isinstance(handler, urllib.request.HTTPRedirectHandler):
                            handler.redirect_request(
                                request, None, error.code, error.msg, error.headers,
                                error.headers["Location"],
                            )
                    raise error
                response = Response(request.full_url)
                return response

        safe_handlers = []
        monkeypatch.setattr(
            "urllib.request.build_opener",
            lambda *handlers: safe_handlers.extend(handlers) or Opener(),
        )
        with pytest.raises(ValueError):
            _import_url_file({"url": "https://example.com/redirect", "name": "redirect.txt"})
        redirect_handler = next(
            handler for handler in safe_handlers
            if isinstance(handler, urllib.request.HTTPRedirectHandler)
        )
        with pytest.raises(ValueError):
            redirect_handler.redirect_request(
                urllib.request.Request("https://example.com/start"),
                None, 302, "redirect", {}, "file:///etc/passwd",
            )
        with pytest.raises(ValueError):
            _import_url_file({"url": "https://example.com/redirect", "name": "redirect.txt"})
        assert not (tmp_path / "workspace" / "redirect.txt").exists()
        result = _import_url_file({"url": "https://example.com/file.txt", "name": "ok.txt"})
        assert result["size"] == 7
        assert (tmp_path / "workspace" / "ok.txt").read_bytes() == b"partial"

    @staticmethod
    def _install_fake_url_download(monkeypatch, workspace: Path, chunks: list) -> None:
        """Route ``_import_url_file`` to a fake public host and canned chunks."""
        import socket

        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 443))],
        )
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter.get_agent_workspace_dir",
            lambda: workspace,
        )

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, size: int):
                if not chunks:
                    return b""
                chunk = chunks.pop(0)
                if isinstance(chunk, Exception):
                    raise chunk
                return chunk

        class Opener:
            def open(self, request, timeout):
                return Response()

        monkeypatch.setattr("urllib.request.build_opener", lambda *handlers: Opener())

    async def test_import_url_overwrite_replaces_existing_file(self, monkeypatch, tmp_path) -> None:
        """overwrite=True 替换同名文件，且不残留临时文件。"""
        from jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter import _import_url_file

        workspace = tmp_path / "workspace"
        workspace.mkdir(parents=True)
        (workspace / "data.txt").write_text("original", encoding="utf-8")
        self._install_fake_url_download(monkeypatch, workspace, [b"replaced"])

        result = _import_url_file({"url": "https://example.com/data.txt", "name": "data.txt"}, overwrite=True)

        assert result["path"] == str(workspace / "data.txt")
        assert (workspace / "data.txt").read_bytes() == b"replaced"
        assert sorted(item.name for item in workspace.iterdir()) == ["data.txt"]

    async def test_import_url_overwrite_failure_keeps_existing_file(self, monkeypatch, tmp_path) -> None:
        """overwrite=True 下载失败时保留原文件，只清理本次创建的临时文件。"""
        import urllib.error

        from jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter import _import_url_file

        workspace = tmp_path / "workspace"
        workspace.mkdir(parents=True)
        (workspace / "data.txt").write_text("original", encoding="utf-8")
        self._install_fake_url_download(monkeypatch, workspace, [b"partial", OSError("connection reset")])

        with pytest.raises(OSError):
            _import_url_file({"url": "https://example.com/data.txt", "name": "data.txt"}, overwrite=True)
        assert (workspace / "data.txt").read_bytes() == b"original"
        assert sorted(item.name for item in workspace.iterdir()) == ["data.txt"]

        class OfflineOpener:
            def open(self, request, timeout):
                raise urllib.error.URLError("offline")

        monkeypatch.setattr("urllib.request.build_opener", lambda *handlers: OfflineOpener())
        with pytest.raises(urllib.error.URLError):
            _import_url_file({"url": "https://example.com/data.txt", "name": "data.txt"}, overwrite=True)
        assert (workspace / "data.txt").read_bytes() == b"original"
        assert sorted(item.name for item in workspace.iterdir()) == ["data.txt"]

    async def test_import_url_without_overwrite_keeps_existing_file(self, monkeypatch, tmp_path) -> None:
        """overwrite=False 遇到同名文件时改用唯一后缀，不删除已有文件。"""
        from jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter import _import_url_file

        workspace = tmp_path / "workspace"
        workspace.mkdir(parents=True)
        (workspace / "data.txt").write_text("original", encoding="utf-8")
        self._install_fake_url_download(monkeypatch, workspace, [b"second"])

        result = _import_url_file({"url": "https://example.com/data.txt", "name": "data.txt"})

        assert result["filename"] == "data-1.txt"
        assert (workspace / "data.txt").read_bytes() == b"original"
        assert (workspace / "data-1.txt").read_bytes() == b"second"

    async def test_im_file_persist(self, monkeypatch, tmp_path) -> None:
        """IM 附件落盘注入目录；非法 base64 拒绝（决策 D6）。"""
        import base64 as _b64

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter.get_agent_workspace_dir",
            lambda: tmp_path,
        )
        data = b"\x89PNG\r\n\x1a\nfake"
        resp = await self._adapter().handle(
            _request(
                ReqMethod.IM_FILE_PERSIST,
                {
                    "platform": "feishu",
                    "category": "images",
                    "filename": "img.png",
                    "data": _b64.b64encode(data).decode("ascii"),
                },
            )
        )
        assert resp.ok is True
        assert resp.payload["file_category"] == "images"
        target = tmp_path / "feishu_files" / "downloads" / "images" / "img.png"
        assert target.read_bytes() == data

        resp = await self._adapter().handle(
            _request(
                ReqMethod.IM_FILE_PERSIST,
                {"platform": "feishu", "category": "files", "filename": "a.txt", "data": "!!!"},
            )
        )
        assert resp.ok is False
        assert resp.payload["code"] == "BAD_REQUEST"

    async def test_media_persist_passes_through_http_persisted_item(
        self, tmp_path
    ) -> None:
        """大图已由 Gateway 经 HTTP bridge 落盘（``_persisted``）：适配器侧直接
        透传落盘记录，不重复解码/写盘（Phase 2 传输取舍）。"""
        from jiuwenswarm.server.runtime.attachments.media_attachments import (
            normalize_chat_media_attachments,
        )

        uploaded = tmp_path / "uploads"
        uploaded.mkdir()
        existing = uploaded / "big.png"
        existing.write_bytes(b"\x89PNG\r\n\x1a\n" + b"data")
        params = {
            "content": "x",
            "media_items": [
                {
                    "type": "image",
                    "mimeType": "image/png",
                    "filename": "big.png",
                    "path": str(existing),
                    "size_bytes": 9,
                    "_persisted": True,
                }
            ],
        }
        normalize_chat_media_attachments(params, session_id="sess-1")
        items = params.get("media_items")
        assert isinstance(items, list) and len(items) == 1
        assert items[0]["path"] == str(existing)
        assert items[0]["size_bytes"] == 12
        assert items[0]["filename"] == "big.png"
        assert "base64Data" not in items[0]

    async def test_media_persist_drops_missing_persisted_item(self, tmp_path) -> None:
        """``_persisted`` 项指向的文件不存在（跨进程路径失效）时视为无效项丢弃。"""
        from jiuwenswarm.server.runtime.attachments.media_attachments import (
            normalize_chat_media_attachments,
        )

        params = {
            "media_items": [
                {
                    "type": "image",
                    "mimeType": "image/png",
                    "path": str(tmp_path / "missing.png"),
                    "_persisted": True,
                }
            ]
        }
        normalize_chat_media_attachments(params, session_id="sess-1")
        assert "media_items" not in params

    async def test_media_discard_deletes_only_session_upload(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.attachments.media_attachments.get_agent_sessions_dir",
            lambda: tmp_path,
        )
        upload_dir = tmp_path / "current-session" / "uploads"
        upload_dir.mkdir(parents=True)
        image = upload_dir / "sample.png"
        image.write_bytes(b"png")
        original = tmp_path / "sample.png"
        original.write_bytes(b"original")

        removed = await self._adapter().handle(
            _request(ReqMethod.MEDIA_DISCARD, {"path": str(image)})
        )
        assert removed.ok is True
        assert removed.payload == {"deleted": True}
        assert not image.exists()

        rejected = await self._adapter().handle(
            _request(ReqMethod.MEDIA_DISCARD, {"path": str(original)})
        )
        assert rejected.ok is False
        assert rejected.payload["code"] == "BAD_REQUEST"
        assert original.read_bytes() == b"original"

        missing_path = await self._adapter().handle(_request(ReqMethod.MEDIA_DISCARD, {}))
        assert missing_path.ok is False
        assert missing_path.payload["code"] == "BAD_REQUEST"


# ── MemoryAdapter ────────────────────────────────────────────────────────────


class TestMemoryAdapter:
    @pytest.fixture(autouse=True)
    def native_memory(self, monkeypatch):
        monkeypatch.setattr("jiuwenswarm.common.memory_config.get_builtin_memory_provider", lambda config: "native")

    async def test_list_uses_agentserver_workspace(self, monkeypatch, tmp_path) -> None:
        captured: dict[str, object] = {}

        async def fake_list(workspace, mode, params):
            captured.update(workspace=workspace, mode=mode, params=params)
            return {"files": [], "mode": mode}

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.memory_adapter.get_agent_workspace_dir",
            lambda: tmp_path,
        )
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.memory_adapter.handle_memory_list",
            fake_list,
        )

        response = await MemoryAdapter().handle(
            _request(ReqMethod.MEMORY_LIST, {"mode": "code"}, channel_id="tui", user_id="authenticated-user")
        )

        assert response.ok is True
        assert captured["workspace"] == str(tmp_path)
        assert captured["mode"] == "code"
        # 路由身份不供给用户态实现，避免其据此选择目录。
        assert "user_id" not in captured["params"]

    async def test_edit_injects_project_dir_from_trusted_dirs(self, monkeypatch) -> None:
        """TUI 前端只传 trusted_dirs/cwd，adapter 必须补全 project_dir 才不误拒项目记忆。

        回归：Phase 3 迁移前 tui_connect 会从 trusted_dirs[0]/cwd 解析 project_dir
        注入 params；MemoryAdapter 若不补全，code 模式项目目录内记忆文件会被
        memory_rpc._validate_edit_path 以 project_dir=None 误判为越界。
        """
        captured: dict[str, object] = {}

        async def fake_edit(workspace, params):
            captured.update(workspace=workspace, params=params)
            return {"path": "p", "editable": True}

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.memory_adapter.handle_memory_edit",
            fake_edit,
        )
        response = await MemoryAdapter().handle(
            _request(
                ReqMethod.MEMORY_EDIT,
                {
                    "path": "/home/user/projects/foo/MEMORY.md",
                    "trusted_dirs": ["/home/user/projects/foo"],
                    "cwd": "/home/user/projects/foo",
                },
                channel_id="tui",
            )
        )

        assert response.ok is True
        assert captured["params"]["project_dir"] == "/home/user/projects/foo"

    async def test_toggle_keeps_legacy_no_project_dir_injection(self, monkeypatch) -> None:
        """memory.toggle 迁移前不注入 project_dir，保持原行为（注入范围只覆盖 4 个入口）。"""
        captured: dict[str, object] = {}

        async def fake_toggle(workspace, mode, params):
            captured.update(workspace=workspace, params=params)
            return {"enabled": True}

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.memory_adapter.handle_memory_toggle",
            fake_toggle,
        )
        response = await MemoryAdapter().handle(
            _request(
                ReqMethod.MEMORY_TOGGLE,
                {"trusted_dirs": ["/home/user/projects/foo"]},
                channel_id="tui",
            )
        )

        assert response.ok is True
        assert "project_dir" not in captured["params"]


# ── ProjectAdapter ───────────────────────────────────────────────────────────


class TestProjectAdapterGit:
    @staticmethod
    def _status() -> SimpleNamespace:
        return SimpleNamespace(
            is_git=True,
            repo_root="/agent-data/workspace/repo",
            branch="main",
            head="abcdef",
            detached=False,
            transient=False,
            upstream="origin/main",
            is_dirty=False,
            staged=0,
            unstaged=0,
            untracked=0,
            conflicted=0,
            local_branches=["main", "feature"],
            remote_branches=["origin/main"],
            error=None,
        )

    @staticmethod
    def _project() -> SimpleNamespace:
        return SimpleNamespace(
            project_id="proj_1",
            name="repo",
            project_dir="/agent-data/workspace/repo",
            work_mode="code",
        )

    async def test_switch_branch_runs_in_agentserver_service(self, monkeypatch) -> None:
        project = self._project()
        captured: dict[str, object] = {}

        class Service:
            def switch_branch(self, received_project, branch, *, require_clean):
                captured.update(project=received_project, branch=branch, require_clean=require_clean)
                return SimpleNamespace(
                    success=True,
                    previous_branch="main",
                    repo_status=TestProjectAdapterGit._status(),
                )

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.project_git.resolve_git_project",
            lambda project_id, *, cache_bust: (project, None, None),
        )
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.project_git.get_project_git_service",
            lambda: Service(),
        )

        response = await ProjectAdapter().handle(
            _request(
                ReqMethod.PROJECT_GIT_SWITCH_BRANCH,
                {"project_id": "proj_1", "branch": "feature", "require_clean": True},
            )
        )

        assert response.ok is True
        assert captured == {"project": project, "branch": "feature", "require_clean": True}
        assert response.payload["current_branch"] == "main"
        assert response.payload["status"]["project_dir"] == project.project_dir

    async def test_create_branch_preserves_structured_git_error(self, monkeypatch) -> None:
        project = self._project()
        git_error = SimpleNamespace(
            code="BRANCH_EXISTS",
            message="branch already exists",
            to_dict=lambda: {"code": "BRANCH_EXISTS", "message": "branch already exists"},
        )

        class Service:
            def create_branch(self, *_args, **_kwargs):
                return SimpleNamespace(success=False, error=git_error)

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.project_git.resolve_git_project",
            lambda project_id, *, cache_bust: (project, None, None),
        )
        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.session.project_git.get_project_git_service",
            lambda: Service(),
        )

        response = await ProjectAdapter().handle(
            _request(ReqMethod.PROJECT_GIT_CREATE_BRANCH, {"project_id": "proj_1", "branch": "feature"})
        )

        assert response.ok is False
        assert response.payload == {
            "error": "branch already exists",
            "code": "BRANCH_EXISTS",
            "detail": {"code": "BRANCH_EXISTS", "message": "branch already exists"},
        }


class TestProjectAdapterSessions:
    async def test_historical_single_user_sessions_ignore_request_user_id(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Directory isolation is authoritative; old metadata owners are not."""
        module = "jiuwenswarm.server.control.store.project_queries"
        monkeypatch.setattr(f"{module}.project_store.list_projects", lambda **_kwargs: [])
        monkeypatch.setattr(
            f"{module}.collect_all_sessions_metadata",
            lambda: [{
                "session_id": "legacy-web-session",
                "channel_id": "web",
                "user_id": "legacy-owner",
                "project_id": "",
                "work_mode": "work",
                "last_user_message_at": 1,
                "last_message_at": 1,
            }],
        )

        response = await ProjectAdapter().handle(
            _request(
                ReqMethod.PROJECT_GET_SESSIONS,
                {"project_id": "default"},
                user_id="current-connection-owner",
            )
        )

        assert response.ok is True
        assert response.payload["total"] == 1
        assert response.payload["sessions"][0]["session_id"] == "legacy-web-session"


# ── HarmonyOSAdapter ─────────────────────────────────────────────────────────


class TestHarmonyOSAdapter:
    async def test_project_init_delegates_to_agentserver(self, monkeypatch) -> None:
        captured: dict[str, object] = {}

        async def fake_project_init(params):
            captured["params"] = params
            return {"ok": True, "context": {"kind": "harmonyos-project"}}

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.harmonyos_adapter.run_harmonyos_project_init",
            fake_project_init,
        )

        response = await HarmonyOSAdapter().handle(
            _request(ReqMethod.HARMONYOS_PROJECT_INIT, {"path": "/tmp/proj"}, channel_id="tui")
        )

        assert response.ok is True
        assert captured["params"] == {"path": "/tmp/proj"}
        assert response.payload["ok"] is True

    async def test_project_init_error_maps_to_bad_request(self, monkeypatch) -> None:
        async def raising_project_init(params):
            raise HarmonyOSProjectError("not a HarmonyOS project")

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.gateway_adapter.harmonyos_adapter.run_harmonyos_project_init",
            raising_project_init,
        )

        response = await HarmonyOSAdapter().handle(
            _request(ReqMethod.HARMONYOS_PROJECT_INIT, {"path": "/tmp/plain"})
        )

        assert response.ok is False
        assert response.payload["code"] == "BAD_REQUEST"
        assert response.payload["error"] == "not a HarmonyOS project"


# ── 协议底座：AdapterRegistry / build_error_response / parse_int_param ───────


class TestAdapterRegistry:
    def test_register_get_contains(self) -> None:
        registry = AdapterRegistry()
        assert not registry.contains(ReqMethod.SESSION_LIST.value)

        registry.register(SessionAdapter())

        assert registry.contains(ReqMethod.SESSION_LIST.value)
        assert isinstance(registry.get(ReqMethod.SESSION_LIST.value), SessionAdapter)
        # SESSION_DELETE / SESSION_RENAME 注册在 SessionAdapter，供 e2a_proxy
        # 单用户离线 fallback 使用。delete 经无 KVC participant 的维护型
        # Runtime 处理；rename 保留离线处理。AgentServer 在线 delete 由更早的 lifecycle
        # handler 交给 Runtime，rename 由 legacy handler 处理。
        assert isinstance(registry.get(ReqMethod.SESSION_DELETE.value), SessionAdapter)
        assert isinstance(registry.get(ReqMethod.SESSION_RENAME.value), SessionAdapter)
        assert registry.get("session.unknown") is None
        assert registry.get(None) is None
        assert ReqMethod.SESSION_LIST.value in registry.methods()

    def test_register_replaces_for_same_method(self) -> None:
        registry = AdapterRegistry()
        registry.register(SessionAdapter())

        class _Other(SessionAdapter):
            pass

        registry.register(_Other())
        assert isinstance(registry.get(ReqMethod.SESSION_LIST.value), _Other)

    def test_each_adapter_registers_all_its_methods(self) -> None:
        """每个适配器声明的方法都能被注册表检索（methods 声明与分发一致）。"""
        adapters = [
            SessionAdapter(),
            WorkspaceFileAdapter(),
            MemoryAdapter(),
            ProjectAdapter(),
            HarmonyOSAdapter(),
            ConfigAdapter(),
        ]
        registry = AdapterRegistry()
        for adapter in adapters:
            registry.register(adapter)
        for adapter in adapters:
            for method in adapter.methods:
                assert registry.contains(method)


@pytest.mark.asyncio
async def test_config_adapter_executes_panel_get_in_agentserver_context() -> None:
    response = await ConfigAdapter().handle(_request(ReqMethod.CONFIG_GET))

    assert response.ok is True
    assert "app_version" in response.payload


@pytest.mark.asyncio
async def test_config_adapter_command_model_forces_local_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The AgentServer-side command must not proxy to Gateway a second time."""
    from jiuwenswarm.common.config_panel import tui_models_handlers

    async def fake_handler(channel, ws, req_id, params, session_id, **kwargs):
        _ = (params, session_id, kwargs)
        await channel.send_response(
            ws, req_id, ok=True, payload={"type": "switched", "current": "m1"}
        )

    monkeypatch.setattr(tui_models_handlers, "command_model_handler", fake_handler)

    response = await ConfigAdapter().handle(
        _request(ReqMethod.COMMAND_MODEL, {"model": "m1"}, channel_id="tui")
    )
    assert response.ok is True
    assert response.payload["current"] == "m1"
    assert response.metadata["config_changed"] is True


@pytest.mark.asyncio
async def test_config_adapter_keeps_browser_config_in_agentserver_directory(monkeypatch) -> None:
    """path.* must use the current AgentServer config, never Gateway config."""
    from jiuwenswarm.common import config as config_module

    current = {"browser": {"chrome_path": "/agent/chrome", "headless": False}}
    updates: list[dict] = []
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setattr(config_module, "get_config", lambda: current)
    monkeypatch.setattr(config_module, "update_browser_in_config", lambda payload: updates.append(payload))
    adapter = ConfigAdapter()

    got = await adapter.handle(_request(ReqMethod.PATH_GET))
    changed = await adapter.handle(
        _request(ReqMethod.PATH_SET, {"chrome_path": "/agent/new-chrome", "headless": True})
    )

    assert got.payload == {
        "chrome_path": "/agent/chrome", "headless": False, "decision_mode": "llm",
        "decision_provider": "typesafe", "jev_key_configured": False,
        "decision_model": "jev-1.13.0", "decision_api_base": "https://api.typesafe.ai/v1",
        "decision_display_name": "",
    }
    assert updates == [{"chrome_path": "/agent/new-chrome", "headless": True}]
    assert changed.metadata["config_changed"] is True
    assert changed.metadata["browser_runtime_restart"] is True


@pytest.mark.asyncio
async def test_config_adapter_resolves_platform_browser_path_for_runtime_restart(monkeypatch) -> None:
    """PATH_GET must return the concrete binary used to identify an active runtime."""
    from jiuwenswarm.common import config as config_module

    current = {
        "browser": {
            "chrome_path": {"default": "  /agent/chrome  "},
            "headless": True,
        }
    }
    monkeypatch.setattr(config_module, "get_config", lambda: current)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)

    response = await ConfigAdapter().handle(_request(ReqMethod.PATH_GET))

    assert response.payload == {
        "chrome_path": "/agent/chrome",
        "headless": True,
        "decision_mode": "llm",
        "decision_provider": "typesafe",
        "jev_key_configured": False,
        "decision_model": "jev-1.13.0",
        "decision_api_base": "https://api.typesafe.ai/v1",
        "decision_display_name": "",
    }


@pytest.mark.asyncio
async def test_config_adapter_resolves_env_browser_path_for_runtime_restart(monkeypatch) -> None:
    """PATH_GET must match the env-expanded binary used by the runtime."""
    from jiuwenswarm.common import config as config_module

    monkeypatch.setenv("JIUWEN_TEST_CHROME", "/agent/chrome")
    monkeypatch.setattr(
        config_module,
        "get_config",
        lambda: {"browser": {"chrome_path": "${JIUWEN_TEST_CHROME}"}},
    )

    response = await ConfigAdapter().handle(_request(ReqMethod.PATH_GET))

    assert response.payload["chrome_path"] == "/agent/chrome"


def _browser_writes(monkeypatch, current: dict) -> list[tuple[str, object]]:
    from jiuwenswarm.common import config as config_module

    writes: list[tuple[str, object]] = []
    monkeypatch.setattr(config_module, "get_config", lambda: current)
    monkeypatch.setattr(config_module, "update_browser_in_config", lambda p: writes.append(("browser", p)))
    monkeypatch.setattr(config_module, "update_browser_decision_in_config", lambda u: writes.append(("decision", u)))
    return writes


def _set(**decision) -> AgentRequest:
    return _request(ReqMethod.PATH_SET, {"chrome_path": "", "headless": True, **decision})


_BROWSER = ("browser", {"chrome_path": "", "headless": True})
_JEV_CONFIG = {"browser": {"decision": {"mode": "llm", "provider": "openrouter", "api_key_env": "TEST_JEV_UI_KEY"}}}
_requires_jev = pytest.mark.skipif(
    importlib.util.find_spec("openjiuwen.harness.tools.browser_move.decision") is None,
    reason="installed openjiuwen has no Jev decision support",
)


@pytest.mark.asyncio
async def test_config_adapter_reports_the_jev_setup_but_never_the_key(monkeypatch) -> None:
    """The Browser settings page shows what the next browser task will use; the key stays server-side."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-secret-value")
    _browser_writes(monkeypatch, {"browser": {"decision": {"mode": "shadow", "provider": "openrouter"}}})
    response = await ConfigAdapter().handle(_request(ReqMethod.PATH_GET))
    assert response.payload["decision_mode"] == "shadow"
    assert response.payload["decision_provider"] == "openrouter"
    assert response.payload["jev_key_configured"] is True
    assert "synthetic-secret-value" not in repr(response.payload)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "decision",
    [{"decision_mode": "shadow"}, {"decision_mode": "hybrid"}, {"decision_mode": "turbo"}, {"decision_provider": "x"}],
)
async def test_config_adapter_refuses_jev_settings_that_cannot_run(monkeypatch, decision) -> None:
    """Without a key (or with an unknown value) Jev would fail at every step: refuse and write nothing."""
    monkeypatch.delenv("TEST_JEV_UI_KEY", raising=False)
    writes = _browser_writes(monkeypatch, _JEV_CONFIG)
    response = await ConfigAdapter().handle(_set(**decision))
    assert response.ok is False and response.payload["code"] == "BAD_REQUEST"
    assert writes == []


@_requires_jev
@pytest.mark.asyncio
async def test_config_adapter_switches_to_jev_when_its_key_is_set(monkeypatch) -> None:
    monkeypatch.setenv("TEST_JEV_UI_KEY", "synthetic-not-used")
    writes = _browser_writes(monkeypatch, _JEV_CONFIG)
    response = await ConfigAdapter().handle(_set(decision_mode="hybrid", decision_provider="openrouter"))
    assert response.ok is True
    assert writes == [_BROWSER, ("decision", {"mode": "hybrid"})]
    assert response.metadata["browser_runtime_restart"] is True


@_requires_jev
@pytest.mark.asyncio
async def test_config_adapter_provider_switch_writes_that_providers_endpoint(monkeypatch) -> None:
    """TypeSafe must not keep OpenRouter's model and endpoint, and needs its own key."""
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    writes = _browser_writes(monkeypatch, {"browser": {"decision": {"mode": "hybrid", "provider": "openrouter"}}})
    refused = await ConfigAdapter().handle(_set(decision_mode="hybrid", decision_provider="typesafe"))
    assert refused.ok is False and "TYPESAFE_API_KEY" in refused.payload["error"] and writes == []

    monkeypatch.setenv("TYPESAFE_API_KEY", "synthetic-not-used")
    response = await ConfigAdapter().handle(_set(decision_mode="hybrid", decision_provider="typesafe"))
    assert response.ok is True
    assert writes[-1] == (
        "decision",
        {
            "provider": "typesafe",
            "model": "jev-1.13.0",
            "api_base": "https://api.typesafe.ai/v1",
            "api_key_env": "TYPESAFE_API_KEY",
        },
    )


@pytest.mark.asyncio
async def test_config_adapter_switches_back_to_llm_without_a_key(monkeypatch) -> None:
    """Turning Jev off must always work, even after its key was removed."""
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    writes = _browser_writes(monkeypatch, {"browser": {"decision": {"mode": "hybrid"}}})
    response = await ConfigAdapter().handle(_set(decision_mode="llm"))
    assert response.ok is True
    assert writes[-1] == ("decision", {"mode": "llm"})


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["LLM", " llm ", "typo"])
async def test_config_adapter_repairs_unrecognized_saved_decision_mode(monkeypatch, mode) -> None:
    writes = _browser_writes(monkeypatch, {"browser": {"decision": {"mode": mode}}})
    response = await ConfigAdapter().handle(_set(decision_mode="llm"))
    assert response.ok is True
    assert response.payload["decision_mode"] == "llm"
    assert writes == [_BROWSER, ("decision", {"mode": "llm"})]


@pytest.mark.asyncio
async def test_config_adapter_unrelated_save_works_while_the_jev_key_is_missing(monkeypatch) -> None:
    """The page resends its whole state; changing the Chrome path must not trip the Jev check."""
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    writes = _browser_writes(monkeypatch, {"browser": {"decision": {"mode": "hybrid"}}})
    response = await ConfigAdapter().handle(_set(decision_mode="hybrid", decision_provider="typesafe"))
    assert response.ok is True and writes == [_BROWSER]


@pytest.mark.asyncio
async def test_config_adapter_leaves_the_decision_alone_for_older_clients(monkeypatch) -> None:
    writes = _browser_writes(monkeypatch, {"browser": {"decision": {"mode": "hybrid"}}})
    response = await ConfigAdapter().handle(_set())
    assert response.ok is True and response.payload["decision_mode"] == "hybrid"
    assert writes == [_BROWSER]


def test_saving_decision_fields_keeps_the_rest_of_the_jev_settings(tmp_path, monkeypatch) -> None:
    from jiuwenswarm.common import config as config_module

    path = tmp_path / "config.yaml"
    path.write_text(
        "browser:\n  headless: false\n  decision:\n    mode: llm # keep me\n"
        "    provider: openrouter\n    min_confidence: 0.55\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", path)
    config_module.update_browser_decision_in_config({"mode": "hybrid", "display_name": "My Jev"})
    saved = path.read_text(encoding="utf-8")
    assert "mode: hybrid" in saved and "provider: openrouter" in saved
    assert "min_confidence: 0.55" in saved and "headless: false" in saved
    assert "display_name: My Jev" in saved



def test_jev_provider_defaults_match_openjiuwen() -> None:
    """jiuwenswarm writes these on a provider switch; they must equal what openjiuwen would pick."""
    decision = pytest.importorskip("openjiuwen.harness.tools.browser_move.decision")
    from jiuwenswarm.common.browser_config import JEV_PROVIDER_DEFAULTS

    for provider, defaults in JEV_PROVIDER_DEFAULTS.items():
        if provider == "custom":
            continue
        resolved = decision.BrowserDecisionConfig(provider=provider)
        assert {k: getattr(resolved, k) for k in defaults} == defaults


@_requires_jev
@pytest.mark.asyncio
async def test_jev_credential_save_read_and_provider_switch(monkeypatch, tmp_path):
    from jiuwenswarm.common import config as config_module
    from jiuwenswarm.common.config_panel import config_set_handlers as handlers

    current = {"browser": {"decision": {"mode": "hybrid", "provider": "openrouter"}}}
    monkeypatch.setenv("TYPESAFE_API_KEY", "")
    monkeypatch.setattr(config_module, "get_config", lambda: current)
    monkeypatch.setattr(handlers, "get_config", lambda: current)
    monkeypatch.setattr(handlers, "get_config_raw", lambda: current)
    monkeypatch.setattr(handlers, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(handlers, "_get_crypto_provider", lambda: None)
    monkeypatch.setattr(config_module, "update_browser_in_config", lambda updates: current["browser"].update(updates))
    monkeypatch.setattr(
        config_module, "update_browser_decision_in_config", lambda updates: current["browser"]["decision"].update(updates)
    )
    adapter = ConfigAdapter()
    credentials = {"jev_typesafe_api_key": "synthetic-provider-key"}
    saved = await adapter.handle(_request(ReqMethod.CONFIG_SAVE_ALL, {"config": credentials}))
    assert saved.ok
    assert current["browser"]["decision"]["provider"] == "openrouter"
    assert "synthetic-provider-key" not in repr(saved.payload)
    read = await adapter.handle(_request(ReqMethod.CONFIG_GET))
    assert read.payload["jev_typesafe_api_key"] == "synthetic-provider-key"
    switched = await adapter.handle(_set(decision_mode="hybrid", decision_provider="typesafe"))
    assert switched.ok and switched.payload["decision_provider"] == "typesafe"
    assert switched.payload["jev_key_configured"] is True
    assert "synthetic-provider-key" not in repr(switched.payload)
    assert current["browser"]["decision"]["api_key_env"] == "TYPESAFE_API_KEY"


@_requires_jev
@pytest.mark.asyncio
async def test_custom_jev_model_and_endpoint_round_trip_through_front(monkeypatch, tmp_path):
    from jiuwenswarm.common import config as config_module
    from jiuwenswarm.common.config_panel import config_set_handlers as handlers
    from jiuwenswarm.server.control import config_service

    current = {"browser": {"decision": {"mode": "hybrid", "provider": "typesafe"}}}
    monkeypatch.setenv("JEV_CUSTOM_API_KEY", "")
    monkeypatch.setattr(config_module, "get_config", lambda: current)
    monkeypatch.setattr(handlers, "get_config", lambda: current)
    monkeypatch.setattr(handlers, "get_config_raw", lambda: current)
    monkeypatch.setattr(handlers, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(handlers, "_get_crypto_provider", lambda: None)
    monkeypatch.setattr(config_service, "_read_raw_config", lambda: current)
    monkeypatch.setattr(config_service, "get_env_file", lambda: tmp_path / ".env")
    monkeypatch.setattr(config_module, "update_browser_in_config", lambda u: current["browser"].update(u))
    monkeypatch.setattr(
        config_module, "update_browser_decision_in_config", lambda u: current["browser"]["decision"].update(u)
    )
    adapter = ConfigAdapter()
    saved = await adapter.handle(_request(ReqMethod.CONFIG_SAVE_ALL, {
        "config": {"jev_custom_api_key": "synthetic-custom-key"},
    }))
    assert saved.ok
    changed = await adapter.handle(_set(
        decision_provider="custom", decision_model="jev-preview",
        decision_api_base="https://jev.example.test/v1",
        decision_display_name="Custom Jev",
    ))
    assert changed.ok
    # Simulate a Front process whose environment predates Runtime's credential write.
    monkeypatch.setenv("JEV_CUSTOM_API_KEY", "")
    reopened = await config_service.handle_config_request(_request(ReqMethod.PATH_GET))
    assert reopened.payload == changed.payload
    assert reopened.payload["decision_provider"] == "custom"
    assert reopened.payload["decision_model"] == "jev-preview"
    assert reopened.payload["decision_api_base"] == "https://jev.example.test/v1"
    assert reopened.payload["decision_display_name"] == "Custom Jev"
    assert current["browser"]["decision"]["display_name"] == "Custom Jev"
    assert reopened.payload["jev_key_configured"] is True
    assert "synthetic-custom-key" not in repr(reopened.payload)
    keys = await config_service.handle_config_request(_request(ReqMethod.CONFIG_GET))
    assert keys.payload["jev_custom_api_key"] == "synthetic-custom-key"


@pytest.mark.asyncio
@pytest.mark.parametrize("api_base", ["", "http://example.test", "https://user:pass@example.test", []])
async def test_invalid_custom_jev_endpoint_does_not_write(monkeypatch, api_base):
    writes = _browser_writes(monkeypatch, _JEV_CONFIG)
    response = await ConfigAdapter().handle(_set(
        decision_provider="custom", decision_api_base=api_base, decision_model="jev-preview",
    ))
    assert response.ok is False
    assert writes == []


class TestBuildErrorResponse:
    def test_build_error_response(self) -> None:
        request = _request(ReqMethod.SESSION_LIST)
        resp = build_error_response(request, "oops", code="BAD_REQUEST")
        assert resp.ok is False
        assert resp.payload == {"error": "oops", "code": "BAD_REQUEST"}
        assert resp.request_id == "req-1"


class TestParseIntParam:
    def test_parse_int_param(self) -> None:
        assert parse_int_param({"limit": 5}, "limit", 20, minimum=1, maximum=200) == 5
        assert parse_int_param({"limit": 5.0}, "limit", 20, minimum=1, maximum=200) == 5
        assert parse_int_param({"limit": "7"}, "limit", 20, minimum=1, maximum=200) == 7
        assert parse_int_param({"limit": 999}, "limit", 20, minimum=1, maximum=200) == 200
        assert parse_int_param({"limit": 0}, "limit", 20, minimum=1, maximum=200) == 1
        assert parse_int_param({"limit": "abc"}, "limit", 20, minimum=1, maximum=200) == 20
        assert parse_int_param({"limit": True}, "limit", 20, minimum=1, maximum=200) == 20
        assert parse_int_param({}, "limit", 20, minimum=1, maximum=200) == 20


@pytest.mark.asyncio
async def test_owner_scopes_set_triggers_async_reload_callback(tmp_path, monkeypatch) -> None:
    """A5 review 回归：SET 分支的 reload 回调链路（inspect 缺失曾致 NameError）。

    ConfigAdapter 生产装配恒带 on_config_saved（_reload_after_config_save 为
    async）——该路径此前无任何测试覆盖，NameError 逃逸到线上才被发现。
    """
    reload_calls: list[tuple[list[str], dict]] = []

    async def on_config_saved(updated_keys=None, *, env_updates=None, config_payload=None, reload_options=None):
        reload_calls.append((list(updated_keys or []), dict(reload_options or {})))
        return True

    # handler 内惰性导入，patch 源模块（config_adapter 不是属性宿主）
    monkeypatch.setattr(
        "jiuwenswarm.common.config.update_permissions_owner_scopes_in_config",
        lambda scopes, guidance: None,
    )
    from jiuwenswarm.server.runtime.gateway_adapter.config_adapter import ConfigAdapter

    adapter = ConfigAdapter(on_config_saved=on_config_saved)

    response = await adapter.handle(
        _request(
            ReqMethod.PERMISSIONS_OWNER_SCOPES_SET,
            {"owner_scopes": {"tool_edit": "allow"}, "deny_guidance_message": "x"},
        )
    )

    assert response.ok is True
    assert response.payload["applied_without_restart"] is True
    assert reload_calls == [(["permissions"], {"reload_scopes": ["permissions"]})]
