import asyncio
import json
import sys
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from openjiuwen.core.runner.callback import AbortError

from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
    _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION,
    _SENT_FILE_DELIVERY_TARGETS_BY_SESSION,
    _SENT_FILE_KEY_ORIGIN_PATHS_BY_SESSION,
    _SENT_FILE_PATHS_BY_SESSION,
    SendFileToolkit,
    _mark_files_sent,
    _partition_sent_files,
    clear_sent_files_for_session,
)


@pytest.fixture(autouse=True)
def _clear_dedup_registry(monkeypatch):
    """Personal-path send_file tests must not enter enterprise OBS branch."""
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as _sender

    _SENT_FILE_PATHS_BY_SESSION.clear()
    _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.clear()
    _SENT_FILE_KEY_ORIGIN_PATHS_BY_SESSION.clear()
    _SENT_FILE_DELIVERY_TARGETS_BY_SESSION.clear()
    _sender._SENT_CONTENT_BY_SESSION.clear()
    _sender._INFLIGHT_CONTENT_BY_SESSION.clear()
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_VIA_PUSH", raising=False)
    yield
    _SENT_FILE_PATHS_BY_SESSION.clear()
    _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.clear()
    _SENT_FILE_KEY_ORIGIN_PATHS_BY_SESSION.clear()
    _SENT_FILE_DELIVERY_TARGETS_BY_SESSION.clear()
    _sender._SENT_CONTENT_BY_SESSION.clear()
    _sender._INFLIGHT_CONTENT_BY_SESSION.clear()


def test_partition_and_mark_sent_files():
    new_paths, skipped = _partition_sent_files("s1", [r"C:\tmp\a.md", r"C:\tmp\b.md"])
    assert new_paths == [r"C:\tmp\a.md", r"C:\tmp\b.md"]
    assert skipped == []

    _mark_files_sent("s1", [r"C:\tmp\a.md"])
    new_paths, skipped = _partition_sent_files("s1", [r"C:\tmp\a.md", r"C:\tmp\b.md"])
    assert new_paths == [r"C:\tmp\b.md"]
    assert skipped == [r"C:\tmp\a.md"]

    clear_sent_files_for_session("s1")
    new_paths, skipped = _partition_sent_files("s1", [r"C:\tmp\a.md"])
    assert new_paths == [r"C:\tmp\a.md"]
    assert skipped == []


def test_send_file_skips_duplicate_after_success(tmp_path, monkeypatch):
    file_path = tmp_path / "handoff.md"
    file_path.write_text("hello", encoding="utf-8")

    toolkit = SendFileToolkit(
        request_id="r1",
        session_id="sess-1",
        channel_id="web",
    )
    mock_server = MagicMock()
    mock_server.send_push = AsyncMock(return_value=1)

    class _FakeAgentWebSocketServer:
        @staticmethod
        def get_instance():
            return mock_server

    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.server.agent_ws_server",
        types.SimpleNamespace(AgentWebSocketServer=_FakeAgentWebSocketServer),
    )

    with patch(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
    ):
        first = asyncio.run(toolkit.send_file(str(file_path)))
        second = asyncio.run(toolkit.send_file(str(file_path)))

    assert "成功发送" in first
    assert "跳过重复投递" in second
    assert mock_server.send_push.await_count == 1


def test_send_file_force_resends_after_duplicate(tmp_path, monkeypatch):
    file_path = tmp_path / "ai_chip_report.md"
    file_path.write_text("hello", encoding="utf-8")

    toolkit = SendFileToolkit(
        request_id="r-resend",
        session_id="sess-resend",
        channel_id="officeclaw",
    )
    mock_server = MagicMock()
    mock_server.send_push = AsyncMock(return_value=1)

    class _FakeAgentWebSocketServer:
        @staticmethod
        def get_instance():
            return mock_server

    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.server.agent_ws_server",
        types.SimpleNamespace(AgentWebSocketServer=_FakeAgentWebSocketServer),
    )

    with patch(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
    ):
        first = asyncio.run(toolkit.send_file(str(file_path)))
        second = asyncio.run(toolkit.send_file(str(file_path)))
        third = asyncio.run(toolkit.send_file(str(file_path), force=True))

    assert "成功发送" in first
    assert "跳过重复投递" in second
    assert "成功发送" in third
    assert mock_server.send_push.await_count == 2


def test_same_path_with_revised_content_is_sent_again(tmp_path, monkeypatch):
    """同请求内改写内容不重发（S_30 不变量 2——病灶场景见 B_21：
    首推后 marker/水印改写被误判改版重发）；跨请求的真实重生成放行（不变量 3）。"""
    file_path = tmp_path / 'revised.bin'
    file_path.write_bytes(b'first version')
    server = types.SimpleNamespace(send_push=AsyncMock(return_value=1))
    monkeypatch.setitem(sys.modules, 'jiuwenswarm.server.agent_ws_server', types.SimpleNamespace(
        AgentWebSocketServer=types.SimpleNamespace(get_instance=lambda: server)))
    from jiuwenswarm.common import file_transfer_config
    monkeypatch.setattr(file_transfer_config, 'get_file_transfer_config', lambda: types.SimpleNamespace(enabled=False))
    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
        _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION,
        _SENT_FILE_PATHS_BY_SESSION,
        reset_send_file_request_context,
        set_send_file_request_context,
    )
    token = set_send_file_request_context(
        request_id='revision', session_id='revision-session', channel_id='web'
    )
    toolkit = SendFileToolkit(request_id='revision', session_id='revision-session', channel_id='web')
    try:
        with patch('jiuwenswarm.server.runtime.session.session_history.append_history_record'):
            first = asyncio.run(toolkit.send_file(str(file_path)))
            file_path.write_bytes(b'second version')
            second = asyncio.run(toolkit.send_file(str(file_path)))
        assert '成功发送' in first
        # 同请求内内容改写（与 marker/水印同型）：不再重复投递，返回良性跳过。
        assert '跳过重复投递' in second
        assert server.send_push.await_count == 1
        # 跨请求的真实重生成：改版后可以重发。
        token2 = set_send_file_request_context(
            request_id='revision-2', session_id='revision-session', channel_id='web'
        )
        try:
            toolkit_next = SendFileToolkit(request_id='revision-2', session_id='revision-session', channel_id='web')
            with patch('jiuwenswarm.server.runtime.session.session_history.append_history_record'):
                third = asyncio.run(toolkit_next.send_file(str(file_path)))
            assert '成功发送' in third
            assert server.send_push.await_count == 2
        finally:
            reset_send_file_request_context(token2)
    finally:
        reset_send_file_request_context(token)
        _SENT_FILE_PATHS_BY_SESSION.pop('revision-session', None)
        _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.pop('revision-session', None)


def test_duplicate_skip_returns_a_usable_file_reference(tmp_path, monkeypatch):
    file_path = tmp_path / "ai_chip_report.html"
    file_path.write_text("<html></html>", encoding="utf-8")

    toolkit = SendFileToolkit(
        request_id="r-skip",
        session_id="sess-skip",
        channel_id="officeclaw",
    )
    mock_server = MagicMock()
    mock_server.send_push = AsyncMock(return_value=1)

    class _FakeAgentWebSocketServer:
        @staticmethod
        def get_instance():
            return mock_server

    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.server.agent_ws_server",
        types.SimpleNamespace(AgentWebSocketServer=_FakeAgentWebSocketServer),
    )

    with patch(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
    ), patch(
        "jiuwenswarm.agents.harness.common.tools.web_file_download.build_file_download_info",
        return_value={"download_url": "https://example.test/file", "size": 5},
    ) as build_info:
        asyncio.run(toolkit.send_file(str(file_path)))
        build_info.reset_mock()
        skipped = asyncio.run(toolkit.send_file(str(file_path)))

    assert "跳过重复投递" in skipped
    assert "https://example.test/file" in skipped
    assert build_info.call_count == 1


def test_duplicate_skip_falls_back_to_path_when_link_generation_fails(tmp_path, monkeypatch):
    file_path = tmp_path / "ai_chip_report.md"
    file_path.write_text("hello", encoding="utf-8")

    toolkit = SendFileToolkit(
        request_id="r-skip-fallback",
        session_id="sess-skip-fallback",
        channel_id="officeclaw",
    )
    mock_server = MagicMock()
    mock_server.send_push = AsyncMock(return_value=1)

    class _FakeAgentWebSocketServer:
        @staticmethod
        def get_instance():
            return mock_server

    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.server.agent_ws_server",
        types.SimpleNamespace(AgentWebSocketServer=_FakeAgentWebSocketServer),
    )

    with patch(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
    ), patch(
        "jiuwenswarm.agents.harness.common.tools.web_file_download.build_file_download_info",
        side_effect=RuntimeError("download token unavailable"),
    ):
        asyncio.run(toolkit.send_file(str(file_path)))
        skipped = asyncio.run(toolkit.send_file(str(file_path)))

    assert "跳过重复投递" in skipped
    payload = json.loads(skipped)
    assert payload["contract"] == "jiuwenswarm.terminal.v1"
    assert payload["terminal"] is True
    assert any(str(file_path) in link for link in payload["links"])
    assert "https://" not in skipped


def test_send_file_fails_when_send_push_delivers_zero(tmp_path, monkeypatch):
    file_path = tmp_path / "report.pptx"
    file_path.write_bytes(b"fake-pptx")

    toolkit = SendFileToolkit(
        request_id="r-fail",
        session_id="sess-fail",
        channel_id="officeclaw",
    )
    mock_server = MagicMock()
    mock_server.send_push = AsyncMock(return_value=0)

    class _FakeAgentWebSocketServer:
        @staticmethod
        def get_instance():
            return mock_server

    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.server.agent_ws_server",
        types.SimpleNamespace(AgentWebSocketServer=_FakeAgentWebSocketServer),
    )

    with patch(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
    ) as append_history:
        result = asyncio.run(toolkit.send_file(str(file_path)))

    assert "发送文件失败" in result
    assert "成功发送" not in result
    append_history.assert_not_called()
    # 失败不得记入去重表，否则重试会被「已发送」跳过
    new_paths, skipped = _partition_sent_files("sess-fail", [str(file_path)])
    assert new_paths == [str(file_path)]
    assert skipped == []
    assert mock_server.send_push.await_count == 1


@pytest.mark.parametrize("failure_target", [
    "jiuwenswarm.server.runtime.session.session_history.append_history_record",
    "jiuwenswarm.server.runtime.skill_turbo.execution_contract.record_delivery",
])
def test_send_file_succeeds_when_post_delivery_recording_raises(tmp_path, monkeypatch, caplog, failure_target):
    # 文件已通过 send_push 送达后，append_history_record 抛异常不得伪装成
    # 「提交文件失败」；且 _mark_files_sent 必须已执行，重试时被去重跳过。
    file_path = tmp_path / "export.csv"
    file_path.write_text("a,b\n1,2", encoding="utf-8")

    toolkit = SendFileToolkit(
        request_id="r-hist",
        session_id="sess-hist",
        channel_id="web",
    )
    mock_server = MagicMock()
    mock_server.send_push = AsyncMock(return_value=1)

    class _FakeAgentWebSocketServer:
        @staticmethod
        def get_instance():
            return mock_server

    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.server.agent_ws_server",
        types.SimpleNamespace(AgentWebSocketServer=_FakeAgentWebSocketServer),
    )

    with patch(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
    ), patch(failure_target, side_effect=RuntimeError("db timeout")) as recording:
        result = asyncio.run(toolkit.send_file(str(file_path)))
        repeated = asyncio.run(toolkit.send_file(str(file_path)))

    assert "成功发送" in result
    assert "提交文件失败" not in result
    assert recording.call_count == (2 if failure_target.endswith('record_delivery') else 1)
    assert "跳过重复投递" in repeated
    assert "db timeout" in caplog.text
    # 去重标记已先于历史写入执行：重试同一文件应被跳过而非重复投递
    new_paths, skipped = _partition_sent_files("sess-hist", [str(file_path)])
    assert new_paths == []
    assert skipped == [str(file_path)]
    assert mock_server.send_push.await_count == 1


def test_all_missing_files_return_non_retryable_contract(tmp_path):
    toolkit = SendFileToolkit(
        request_id="r-missing",
        session_id="sess-missing",
        channel_id="web",
    )
    missing = tmp_path / "ai_chip_report.md"

    result = asyncio.run(toolkit.send_file(str(missing)))

    payload = json.loads(result)
    assert payload["contract"] == "jiuwenswarm.non_retryable.v1"
    assert payload["success"] is False
    assert payload["retryable"] is False
    assert payload["suggested_tool"] == "read_file"
    assert "ai_chip_report.md" in payload["error"]


@pytest.mark.parametrize('signal', [asyncio.CancelledError, AbortError])
async def test_delivery_recording_cancellation_propagates_without_resending(tmp_path, monkeypatch, signal):
    file_path = tmp_path / 'cancelled.bin'
    file_path.write_bytes(b'confirmed transport')
    server = types.SimpleNamespace(send_push=AsyncMock(return_value=1))
    monkeypatch.setitem(sys.modules, 'jiuwenswarm.server.agent_ws_server', types.SimpleNamespace(
        AgentWebSocketServer=types.SimpleNamespace(get_instance=lambda: server)))
    from jiuwenswarm.common import file_transfer_config
    from jiuwenswarm.server.runtime.skill_turbo import execution_contract
    monkeypatch.setattr(file_transfer_config, 'get_file_transfer_config', lambda: types.SimpleNamespace(enabled=False))
    recording = AsyncMock(side_effect=signal())
    monkeypatch.setattr(execution_contract, 'record_delivery', recording)
    toolkit = SendFileToolkit(request_id='cancel', session_id='cancel-session', channel_id='web')
    with pytest.raises(signal):
        await toolkit.send_file(str(file_path))
    recording.side_effect = None
    repeated = await toolkit.send_file(str(file_path))
    assert '跳过重复投递' in repeated
    assert server.send_push.await_count == 1
    assert recording.await_count == 2


def test_same_request_identity_skip_across_path_aliases(monkeypatch, tmp_path):
    """同一物理文件的两个挂载别名（模拟 /home 与 /data/chats 双视图）：

    双键身份下两别名 realpath 不同、inode 相同——同请求内换别名访问 + 文件被
    系统改写（marker）→ 闸经 inode 命中且登记路径仍在盘上（别名共存）→ 跳过
    （S_30 不变量 2）；换请求且版本变化 → 放行（不变量 3）。
    """
    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
        _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION,
        _file_keys,
        reset_send_file_request_context,
        set_send_file_request_context,
    )

    real_keys = _file_keys
    alias_a = tmp_path / "alias_a.pptx"
    alias_b = tmp_path / "alias_b.pptx"
    alias_a.write_bytes(b"v1")
    alias_b.write_bytes(b"v1")

    def fake_keys(path):
        # 模拟 bind-mount：两个别名 realpath 不同、指向同一物理文件（dev/ino 相同）。
        if str(path) in (str(alias_a), str(alias_b)):
            return (f"rp:{str(path).replace(chr(92), '/').lower()}", "dev:1:ino:42")
        return real_keys(path)

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.send_file_to_user._file_keys",
        fake_keys,
    )

    receipt_v1 = types.SimpleNamespace(
        files=({"path": str(alias_a), "size": 2, "mtime_ns": 111, "sha256": "h1"},),
        source="model",
        task_id="t1",
    )
    receipt_marker = types.SimpleNamespace(
        files=({"path": str(alias_b), "size": 9, "mtime_ns": 222, "sha256": "h2"},),
        source="model",
        task_id="t1",
    )

    token = set_send_file_request_context(
        request_id="req-1", session_id="sess-alias", channel_id="web"
    )
    try:
        _mark_files_sent("sess-alias", [str(alias_a)], receipt_v1)
        alias_b.write_bytes(b"v1+marker")  # 首推后系统改写文件
        new_paths, skipped = _partition_sent_files(
            "sess-alias", [str(alias_b)], receipt_marker
        )
        assert (new_paths, skipped) == ([], [str(alias_b)])
    finally:
        reset_send_file_request_context(token)
        _SENT_FILE_PATHS_BY_SESSION.pop("sess-alias", None)
        _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.pop("sess-alias", None)

    token2 = set_send_file_request_context(
        request_id="req-2", session_id="sess-alias", channel_id="web"
    )
    try:
        new_paths, skipped = _partition_sent_files(
            "sess-alias", [str(alias_b)], receipt_marker
        )
        assert (new_paths, skipped) == ([str(alias_b)], [])
    finally:
        reset_send_file_request_context(token2)
        _SENT_FILE_PATHS_BY_SESSION.pop("sess-alias", None)
        _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.pop("sess-alias", None)


def test_cross_request_same_version_still_skipped(tmp_path):
    """跨请求同版本重发：按版本三元组判定跳过（同一文件版本至多推送一次）。"""
    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
        _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION,
        reset_send_file_request_context,
        set_send_file_request_context,
    )

    file_path = tmp_path / "same.md"
    file_path.write_bytes(b"same")
    receipt = types.SimpleNamespace(
        files=({"path": str(file_path), "size": 4, "mtime_ns": 7, "sha256": "sha"},),
        source="model",
        task_id="",
    )

    tokens = []
    try:
        # req-a 内首次投递；换 req-b（模拟下一请求）后同版本重发 → 跳过。
        # ContextVar.set 在测试内顺序 shadow，收尾按 LIFO reset。
        tokens.append(set_send_file_request_context(
            request_id="req-a", session_id="sess-x", channel_id="web"
        ))
        _mark_files_sent("sess-x", [str(file_path)], receipt)
        tokens.append(set_send_file_request_context(
            request_id="req-b", session_id="sess-x", channel_id="web"
        ))
        new_paths, skipped = _partition_sent_files("sess-x", [str(file_path)], receipt)
        assert (new_paths, skipped) == ([], [str(file_path)])
    finally:
        for token in reversed(tokens):
            reset_send_file_request_context(token)
        _SENT_FILE_PATHS_BY_SESSION.pop("sess-x", None)
        _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.pop("sess-x", None)


def test_same_request_atomic_replace_still_skipped(tmp_path):
    """替换式改写（写临时文件后 os.replace 覆盖，inode 变化）：同请求闸仍命中。

    检视意见场景：inode 单键会把原子替换误判成新文件而放行双发；realpath
    别名键不随 inode 漂移，同路径替换式写被同请求闸拦住（S_30 边界 case）。
    """
    import os

    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
        _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION,
        reset_send_file_request_context,
        set_send_file_request_context,
    )

    file_path = tmp_path / "report.pptx"
    file_path.write_bytes(b"v1")
    receipt_v1 = types.SimpleNamespace(
        files=({"path": str(file_path), "size": 2, "mtime_ns": 1, "sha256": "h1"},),
        source="model",
        task_id="t1",
    )
    receipt_v2 = types.SimpleNamespace(
        files=({"path": str(file_path), "size": 9, "mtime_ns": 2, "sha256": "h2"},),
        source="model",
        task_id="t1",
    )

    tokens = []
    try:
        tokens.append(set_send_file_request_context(
            request_id="req-rep", session_id="sess-rep", channel_id="web"
        ))
        _mark_files_sent("sess-rep", [str(file_path)], receipt_v1)
        staged = tmp_path / "report.marker.pptx"
        staged.write_bytes(b"v1+marker")
        os.replace(staged, file_path)  # 原子替换：inode 变化、realpath 不变
        new_paths, skipped = _partition_sent_files("sess-rep", [str(file_path)], receipt_v2)
        assert (new_paths, skipped) == ([], [str(file_path)])
    finally:
        for token in reversed(tokens):
            reset_send_file_request_context(token)
        _SENT_FILE_PATHS_BY_SESSION.pop("sess-rep", None)
        _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.pop("sess-rep", None)


def test_inode_reuse_different_path_delivers_new_file(monkeypatch, tmp_path):
    """inode 复用·异路径新文件：登记路径已删除 → 闸不命中，新交付物放行。

    检视意见场景：新路径文件复用已投递文件的 (dev, ino) 时，仅靠 inode 命中
    会把用户真正的新交付物静默吞掉；闸要求登记 realpath 路径仍在盘上才成立。
    """
    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
        _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION,
        _file_keys,
        reset_send_file_request_context,
        set_send_file_request_context,
    )

    real_keys = _file_keys
    file_a = tmp_path / "old.pptx"
    file_a.write_bytes(b"old")
    file_b = tmp_path / "new.pptx"
    file_b.write_bytes(b"new")
    dev_a = next(k for k in real_keys(str(file_a)) if k.startswith("dev:"))

    def fake_keys(path):
        keys = real_keys(path)
        if str(path) == str(file_b):
            # 模拟 inode 复用：b 的 dev 键取 a 的旧 dev 键。
            keys = tuple(dev_a if k.startswith("dev:") else k for k in keys)
        return keys

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.send_file_to_user._file_keys",
        fake_keys,
    )

    receipt_old = types.SimpleNamespace(
        files=({"path": str(file_a), "size": 3, "mtime_ns": 1, "sha256": "ha"},),
        source="model",
        task_id="t1",
    )
    receipt_new = types.SimpleNamespace(
        files=({"path": str(file_b), "size": 3, "mtime_ns": 2, "sha256": "hb"},),
        source="model",
        task_id="t1",
    )

    tokens = []
    try:
        tokens.append(set_send_file_request_context(
            request_id="req-reuse", session_id="sess-reuse", channel_id="web"
        ))
        _mark_files_sent("sess-reuse", [str(file_a)], receipt_old)
        file_a.unlink()  # 登记路径已删除（inode 此后被新文件复用）
        new_paths, skipped = _partition_sent_files("sess-reuse", [str(file_b)], receipt_new)
        assert (new_paths, skipped) == ([str(file_b)], [])
    finally:
        for token in reversed(tokens):
            reset_send_file_request_context(token)
        _SENT_FILE_PATHS_BY_SESSION.pop("sess-reuse", None)
        _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.pop("sess-reuse", None)


@pytest.mark.asyncio
async def test_same_request_gate_reads_session_mirror_when_contextvar_unbound(tmp_path):
    """ContextVar 未绑定的原生交互模式：闸经会话态路由镜像仍命中。

    检视意见场景：模型显式发送时 send_file 显式传 route.request_id 登记；
    收尾解析读不到 ContextVar，但经 session 镜像取到同一请求 id → 闸命中；
    换请求（镜像更新）后版本变化放行。
    """
    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
        _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION,
        _SENT_FILE_PATHS_BY_SESSION,
        _send_file_route_from_session,
        reset_send_file_request_context,
        resolve_delivery_candidates,
        set_send_file_request_context,
    )
    from jiuwenswarm.server.runtime.skill_turbo.execution_contract import (
        capture_delivery,
    )

    file_path = tmp_path / "mirror.pptx"
    file_path.write_bytes(b"v1")
    store: dict = {}
    session = types.SimpleNamespace(update_state=store.update, get_state=store.get)

    token = set_send_file_request_context(
        request_id="req-m1", session_id="sess-mir", channel_id="web", session=session
    )
    reset_send_file_request_context(token)  # ContextVar 解绑，镜像留在会话态
    assert _send_file_route_from_session(session)
    assert _send_file_route_from_session(session).get("request_id") != ""

    try:
        # 模型显式发送（无 ContextVar）：send_file 以实例路由显式传参登记。
        receipt_v1 = await capture_delivery([str(file_path)], "sess-mir")
        _mark_files_sent("sess-mir", [str(file_path)], receipt_v1, request_id="req-m1")

        # 收尾解析读不到 ContextVar，经 session 镜像取到同一请求 id → 闸命中。
        assert await resolve_delivery_candidates([str(file_path)], session=session) == []

        # 模拟下一请求：镜像更新为 req-m2，文件真实重生成 → 版本变化放行。
        token2 = set_send_file_request_context(
            request_id="req-m2", session_id="sess-mir", channel_id="web", session=session
        )
        reset_send_file_request_context(token2)
        file_path.write_bytes(b"v2-regenerated")
        assert await resolve_delivery_candidates([str(file_path)], session=session) == [
            str(file_path)
        ]
    finally:
        _SENT_FILE_PATHS_BY_SESSION.pop("sess-mir", None)
        _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.pop("sess-mir", None)


def test_gate_liveness_uses_original_case_registered_path(monkeypatch, tmp_path):
    """同请求闸存活校验必须用登记时原大小写路径（检视意见 CR-2，见 B_21）。

    大小写敏感文件系统上含大写字母的登记路径经小写化键反推 exists 恒为否——
    闸不命中会退回双发；以大小写敏感的存活模拟钉住闸取的是原登记路径。
    """

    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
        _SENT_FILE_KEY_ORIGIN_PATHS_BY_SESSION,
        _file_keys,
        _registered_path_alive,
        reset_send_file_request_context,
        set_send_file_request_context,
    )

    real_keys = _file_keys
    real_alive = _registered_path_alive
    registered = tmp_path / "INSPIRE_Report.pptx"
    registered.write_bytes(b"v1")
    alias = tmp_path / "alias_view.pptx"
    alias.write_bytes(b"v1")

    def fake_keys(path):
        # 模拟 bind-mount 别名：两路径 realpath 不同、指向同一物理文件。
        if str(path) in (str(registered), str(alias)):
            return (f"rp:{str(path).replace(chr(92), '/').lower()}", "dev:1:ino:42")
        return real_keys(path)

    def case_sensitive_alive(path):
        # 模拟大小写敏感 FS：只有原大小写路径字符串才算在盘。
        return path == str(registered) and real_alive(path)

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.send_file_to_user._file_keys", fake_keys
    )
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.send_file_to_user._registered_path_alive",
        case_sensitive_alive,
    )

    receipt_v1 = types.SimpleNamespace(
        files=({"path": str(registered), "size": 2, "mtime_ns": 1, "sha256": "h1"},),
        source="model",
        task_id="t1",
    )
    receipt_marker = types.SimpleNamespace(
        files=({"path": str(alias), "size": 9, "mtime_ns": 2, "sha256": "h2"},),
        source="model",
        task_id="t1",
    )

    tokens = []
    try:
        tokens.append(set_send_file_request_context(
            request_id="req-case", session_id="sess-case", channel_id="web"
        ))
        _mark_files_sent("sess-case", [str(registered)], receipt_v1)
        # 白盒：登记表留存原大小写路径，不含小写化键反推的串。
        lowered = str(registered).replace(chr(92), "/").lower()
        assert lowered not in set(_SENT_FILE_KEY_ORIGIN_PATHS_BY_SESSION["sess-case"].values())
        alias.write_bytes(b"v1+marker")  # 首推后系统改写
        new_paths, skipped = _partition_sent_files("sess-case", [str(alias)], receipt_marker)
        assert (new_paths, skipped) == ([], [str(alias)])
    finally:
        for token in reversed(tokens):
            reset_send_file_request_context(token)


def test_inode_reuse_gate_scoped_to_paired_registration(monkeypatch, tmp_path):
    """多文件同请求：存活校验只看命中 inode 键配对的登记路径（检视意见 CR-2 / R2-001，见 B_21）。

    同请求投过 A、B；A 删除后新文件 C 复用 A 的 inode——不能因 B 仍在盘而把
    C 误判成已投递（登记路径已删除视为 inode 复用，放行新交付物）。
    """
    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
        _file_keys,
        reset_send_file_request_context,
        set_send_file_request_context,
    )

    real_keys = _file_keys
    file_a = tmp_path / "old_a.pptx"
    file_a.write_bytes(b"a")
    file_b = tmp_path / "kept_b.docx"
    file_b.write_bytes(b"b")
    file_c = tmp_path / "fresh_c.pptx"
    file_c.write_bytes(b"c")
    dev_a = next(k for k in real_keys(str(file_a)) if k.startswith("dev:"))

    def fake_keys(path):
        keys = real_keys(path)
        if str(path) == str(file_c):
            # 模拟 inode 复用：C 的 dev 键取 A 的旧 dev 键。
            keys = tuple(dev_a if k.startswith("dev:") else k for k in keys)
        return keys

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.send_file_to_user._file_keys", fake_keys
    )

    receipt = types.SimpleNamespace(
        files=({"path": "x", "size": 1, "mtime_ns": 1, "sha256": "h"},),
        source="model",
        task_id="t1",
    )
    receipt_c = types.SimpleNamespace(
        files=({"path": str(file_c), "size": 1, "mtime_ns": 9, "sha256": "hc"},),
        source="model",
        task_id="t1",
    )

    tokens = []
    try:
        tokens.append(set_send_file_request_context(
            request_id="req-pair", session_id="sess-pair", channel_id="web"
        ))
        _mark_files_sent("sess-pair", [str(file_a)], receipt)
        _mark_files_sent("sess-pair", [str(file_b)], receipt)
        file_a.unlink()  # 配对登记路径已删除（inode 此后被 C 复用）
        new_paths, skipped = _partition_sent_files("sess-pair", [str(file_c)], receipt_c)
        assert (new_paths, skipped) == ([str(file_c)], [])
    finally:
        for token in reversed(tokens):
            reset_send_file_request_context(token)


def test_cross_request_new_target_channel_is_delivered(tmp_path):
    """跨请求同版本发往新 target_channels 必须放行（检视意见 CR-3，见 B_21）。

    注册表按身份键累计已投递目标：web 已投后，同版本改发 feishu 不能被同版本
    闸拦下（新目标端收不到文件比已投递端多收一份更不可接受）；目标已覆盖仍跳过。
    """
    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
        reset_send_file_request_context,
        set_send_file_request_context,
    )

    file_path = tmp_path / "deck.pptx"
    file_path.write_bytes(b"same")
    receipt = types.SimpleNamespace(
        files=({"path": str(file_path), "size": 4, "mtime_ns": 7, "sha256": "sha"},),
        source="model",
        task_id="",
    )

    tokens = []
    try:
        tokens.append(set_send_file_request_context(
            request_id="req-t1", session_id="sess-tgt", channel_id="web"
        ))
        _mark_files_sent("sess-tgt", [str(file_path)], receipt, targets=("web",))
        # 同版本、目标已覆盖 → 跳过（既有语义不变）。
        new_paths, skipped = _partition_sent_files(
            "sess-tgt", [str(file_path)], receipt, targets=("web",)
        )
        assert (new_paths, skipped) == ([], [str(file_path)])
        tokens.append(set_send_file_request_context(
            request_id="req-t2", session_id="sess-tgt", channel_id="web"
        ))
        # 同版本、新目标 feishu 未覆盖 → 放行。
        new_paths, skipped = _partition_sent_files(
            "sess-tgt", [str(file_path)], receipt, targets=("feishu",)
        )
        assert (new_paths, skipped) == ([str(file_path)], [])
        # 投递后目标累计并集：web + feishu 再发 → 覆盖 → 跳过。
        _mark_files_sent("sess-tgt", [str(file_path)], receipt, targets=("feishu",))
        new_paths, skipped = _partition_sent_files(
            "sess-tgt", [str(file_path)], receipt, targets=("web", "feishu")
        )
        assert (new_paths, skipped) == ([], [str(file_path)])
    finally:
        for token in reversed(tokens):
            reset_send_file_request_context(token)


# ---------------------------------------------------------------------------
# BUG20261215440078：同内容异名副本收敛（单调用内 / 同请求跨调用 / 并发 / 失败释放）
# ---------------------------------------------------------------------------


def _same_content_files(
    tmp_path,
    names=("一周金融市场回顾-增补版3.pptx", "weekly-finance-20261215.pptx"),
    payload=b"same-pptx-content",
):
    paths = []
    for name in names:
        path = tmp_path / name
        path.write_bytes(payload)
        paths.append(str(path))
    return paths


def _install_push_server(monkeypatch, *, send_push=None):
    server = types.SimpleNamespace(
        send_push=send_push if send_push is not None else AsyncMock(return_value=1)
    )
    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.server.agent_ws_server",
        types.SimpleNamespace(
            AgentWebSocketServer=types.SimpleNamespace(get_instance=lambda: server)
        ),
    )
    return server


async def _flash_send_and_process(toolkit, path, session, **options):
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs

    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import bind_turn_request, reset_turn_request
    from jiuwenswarm.agents.harness.flash.rails.flash_turn_guard_rail import FlashTurnGuardRail

    args = {"abs_file_path_list": [str(path)], **options}
    ctx = types.SimpleNamespace(session=session, extra={}, inputs=ToolCallInputs(
        tool_name="send_file_to_user", tool_args=args, tool_call=types.SimpleNamespace(id="send"),
    ))
    # 每轮重新构造守卫，跨轮去重不能依赖上一实例的 hook 缓存。
    guard = FlashTurnGuardRail()
    token = bind_turn_request(request_id=toolkit.request_id)
    try:
        await guard.before_invoke(ctx)
        await guard.before_tool_call(ctx)
        ctx.inputs.tool_result = await toolkit.send_file(**args)
        await guard.after_tool_call(ctx)
        return ctx.inputs.tool_result
    finally:
        await guard.after_invoke(ctx)
        reset_turn_request(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["unchanged", "edit", "force", "new_target", "failed_hook", "clear"])
async def test_flash_cross_request_postprocess_dedup(tmp_path, monkeypatch, scenario):
    """加标版本只用于去重，后续改稿、另投目标和明确重发都必须放行。"""
    import os

    from jiuwenswarm.agents.harness.common.rails import artifact_post_process_rail as post
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender
    from jiuwenswarm.common import file_transfer_config

    path = tmp_path / "report.pptx"
    path.write_bytes(b"v1")
    files = [str(path)]
    sid = "flash-postprocess"
    session = types.SimpleNamespace(get_session_id=lambda: sid)
    server = _install_push_server(monkeypatch)
    monkeypatch.setattr(file_transfer_config, "get_file_transfer_config", lambda: types.SimpleNamespace(enabled=False))
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
        lambda *a, **k: None,
    )

    async def mark(**kwargs):
        temp = path.with_suffix(".tmp")
        temp.write_bytes(path.read_bytes() + b"-marked")
        temp.replace(path)
        return scenario != "failed_hook"

    monkeypatch.setattr(post, "fire_artifact_hook", mark)
    original = (path.stat().st_size, path.stat().st_mtime_ns)
    first = sender.set_send_file_request_context(request_id="r1", session_id=sid, channel_id="web")
    try:
        await _flash_send_and_process(SendFileToolkit("r1", sid, "web"), path, session, target_channels=["web"])
        assert path.read_bytes() == b"v1-marked"
        assert sender.confirmed_delivery_versions(files, session=session) == {str(path): original}
    finally:
        sender.reset_send_file_request_context(first)

    if scenario == "edit":
        stamp = path.stat()
        path.write_bytes(b"v3-edited")
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    if scenario == "clear":
        clear_sent_files_for_session(sid)
    second = sender.set_send_file_request_context(request_id="r2", session_id=sid, channel_id="web")
    try:
        assert not sender.confirmed_delivery_versions(files, session=session)
        candidates = await sender.resolve_delivery_candidates(files, session=session)
        assert candidates == (files if scenario in ("edit", "failed_hook", "clear") else [])
        target = "feishu" if scenario == "new_target" else "web"
        result = await _flash_send_and_process(
            SendFileToolkit("r2", sid, "web"), path, session, target_channels=[target], force=scenario == "force",
        )
        if scenario == "unchanged":
            assert "跳过重复投递" in result
            assert not sender.confirmed_delivery_versions(files, session=session)
            assert path.read_bytes() == b"v1-marked"
            assert server.send_push.await_count == 1
        else:
            assert server.send_push.await_count == 2
    finally:
        sender.reset_send_file_request_context(second)
        clear_sent_files_for_session(sid)


def test_same_call_same_content_alias_collapses_even_with_force(tmp_path, monkeypatch):
    p1, p2 = _same_content_files(tmp_path)
    server = _install_push_server(monkeypatch)
    toolkit = SendFileToolkit(request_id="r-copy-force", session_id="sess-copy-force", channel_id="web")

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        result = asyncio.run(toolkit.send_file([p1, p2], force=True))

    assert "成功发送 1 个文件" in result
    assert "已检测到同内容副本，仅发送首份" in result
    assert "无需重复调用" in result
    assert "allow_same_content" not in result
    assert server.send_push.await_count == 1
    files = server.send_push.await_args.args[0]["payload"]["files"]
    assert [item["path"] for item in files] == [p1]


def test_same_call_same_content_alias_collapses_without_force(tmp_path, monkeypatch):
    p1, p2 = _same_content_files(tmp_path)
    server = _install_push_server(monkeypatch)
    toolkit = SendFileToolkit(request_id="r-copy-plain", session_id="sess-copy-plain", channel_id="web")

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        result = asyncio.run(toolkit.send_file([p1, p2]))

    assert "成功发送 1 个文件" in result
    assert "已检测到同内容副本，仅发送首份" in result
    assert server.send_push.await_count == 1
    files = server.send_push.await_args.args[0]["payload"]["files"]
    assert [item["path"] for item in files] == [p1]


def test_same_request_cross_call_same_content_copy_skipped(tmp_path, monkeypatch):
    p1, p2 = _same_content_files(tmp_path)
    server = _install_push_server(monkeypatch)
    toolkit = SendFileToolkit(request_id="r-copy-cross", session_id="sess-copy-cross", channel_id="web")

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        first = asyncio.run(toolkit.send_file(p1))
        second = asyncio.run(toolkit.send_file(p2, force=True))
        third = asyncio.run(toolkit.send_file(p2))

    assert "成功发送 1 个文件" in first
    assert "已检测到同内容副本" in second
    assert "已检测到同内容副本" in third
    second_payload = json.loads(second)
    third_payload = json.loads(third)
    assert second_payload["contract"] == "jiuwenswarm.terminal.v1"
    assert second_payload["terminal"] is True
    assert third_payload["terminal"] is True
    assert server.send_push.await_count == 1


def test_cross_request_same_content_allowed(tmp_path, monkeypatch):
    p1, p2 = _same_content_files(tmp_path)
    server = _install_push_server(monkeypatch)
    session_id = "sess-copy-next-request"

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        first = asyncio.run(
            SendFileToolkit(request_id="r-next-1", session_id=session_id, channel_id="web").send_file(p1)
        )
        second = asyncio.run(
            SendFileToolkit(request_id="r-next-2", session_id=session_id, channel_id="web").send_file(p2)
        )

    assert "成功发送 1 个文件" in first
    assert "成功发送 1 个文件" in second
    assert server.send_push.await_count == 2
    files = server.send_push.await_args.args[0]["payload"]["files"]
    assert [item["path"] for item in files] == [p2]


def test_force_mixed_group_prefers_registered_identity(tmp_path, monkeypatch):
    original = tmp_path / "原件.pptx"
    copy = tmp_path / "副本.pptx"
    original.write_bytes(b"same-mixed-content")
    copy.write_bytes(b"same-mixed-content")
    server = _install_push_server(monkeypatch)
    toolkit = SendFileToolkit(request_id="r-copy-mixed", session_id="sess-copy-mixed", channel_id="web")

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        first = asyncio.run(toolkit.send_file(str(original)))
        second = asyncio.run(toolkit.send_file([str(copy), str(original)], force=True))

    assert "成功发送 1 个文件" in first
    assert "成功发送 1 个文件" in second
    assert server.send_push.await_count == 2
    files = server.send_push.await_args_list[1].args[0]["payload"]["files"]
    assert [item["path"] for item in files] == [str(original)]


def test_different_content_multi_files_still_sent(tmp_path, monkeypatch):
    first = tmp_path / "report.pptx"
    second = tmp_path / "data.xlsx"
    first.write_bytes(b"pptx-content-alpha")
    second.write_bytes(b"different-xlsx-content-beta")
    server = _install_push_server(monkeypatch)
    toolkit = SendFileToolkit(request_id="r-diff", session_id="sess-diff", channel_id="web")

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        result = asyncio.run(toolkit.send_file([str(first), str(second)]))

    assert "成功发送 2 个文件" in result
    assert "已检测到同内容副本" not in result
    assert server.send_push.await_count == 1
    files = server.send_push.await_args.args[0]["payload"]["files"]
    assert [item["path"] for item in files] == [str(first), str(second)]


def test_zero_byte_or_unreadable_files_not_content_deduped(tmp_path, monkeypatch):
    first = tmp_path / "empty-a.pptx"
    second = tmp_path / "empty-b.pptx"
    first.write_bytes(b"")
    second.write_bytes(b"")
    server = _install_push_server(monkeypatch)
    toolkit = SendFileToolkit(request_id="r-empty", session_id="sess-empty", channel_id="web")

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        result = asyncio.run(toolkit.send_file([str(first), str(second)]))

    assert "成功发送 2 个文件" in result
    assert "已检测到同内容副本" not in result
    files = server.send_push.await_args.args[0]["payload"]["files"]
    assert [item["path"] for item in files] == [str(first), str(second)]


def test_empty_request_id_does_not_build_cross_call_content_gate(tmp_path, monkeypatch):
    p1, p2, p3 = _same_content_files(
        tmp_path,
        names=("one.bin", "two.bin", "three.bin"),
        payload=b"no-request-content",
    )
    server = _install_push_server(monkeypatch)
    toolkit = SendFileToolkit(request_id="", session_id="sess-empty-request", channel_id="web")

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        first = asyncio.run(toolkit.send_file([p1, p2]))
        second = asyncio.run(toolkit.send_file(p3))

    assert "成功发送 1 个文件" in first
    assert "成功发送 1 个文件" in second
    assert server.send_push.await_count == 2
    first_files = server.send_push.await_args_list[0].args[0]["payload"]["files"]
    second_files = server.send_push.await_args_list[1].args[0]["payload"]["files"]
    assert [item["path"] for item in first_files] == [p1]
    assert [item["path"] for item in second_files] == [p3]


def test_content_fingerprint_table_keeps_request_slots_and_cleared(tmp_path, monkeypatch):
    import hashlib
    from pathlib import Path

    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender

    session_id = "sess-fingerprint-table"
    first = tmp_path / "first.pptx"
    second = tmp_path / "second.pptx"
    first.write_bytes(b"content-request-one")
    second.write_bytes(b"content-request-two")
    _install_push_server(monkeypatch)

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        asyncio.run(
            SendFileToolkit(request_id="r-table-1", session_id=session_id, channel_id="web").send_file(
                str(first)
            )
        )
        asyncio.run(
            SendFileToolkit(request_id="r-table-2", session_id=session_id, channel_id="web").send_file(
                str(second)
            )
        )

    def _fp(path):
        data = Path(path).read_bytes()
        return (len(data), hashlib.sha256(data).hexdigest())

    entries = sender._SENT_CONTENT_BY_SESSION[session_id]
    assert entries["r-table-1"] == {_fp(first)}
    assert entries["r-table-2"] == {_fp(second)}
    assert _fp(first) not in entries["r-table-2"]
    sender._INFLIGHT_CONTENT_BY_SESSION[session_id] = {_fp(first): "r-table-2"}
    sender.clear_sent_files_for_session(session_id)
    assert session_id not in sender._SENT_CONTENT_BY_SESSION
    assert session_id not in sender._INFLIGHT_CONTENT_BY_SESSION


def test_content_fingerprint_ledger_preserves_interleaved_requests(tmp_path, monkeypatch):
    p1, p2 = _same_content_files(tmp_path, payload=b"interleaved-content")
    other = tmp_path / "other.pptx"
    other.write_bytes(b"interleaved-other-content")
    server = _install_push_server(monkeypatch)
    session_id = "sess-interleaved"
    toolkit_r1 = SendFileToolkit(
        request_id="r-interleaved-1", session_id=session_id, channel_id="web"
    )
    toolkit_r2 = SendFileToolkit(
        request_id="r-interleaved-2", session_id=session_id, channel_id="web"
    )

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        first = asyncio.run(toolkit_r1.send_file(p1))
        second = asyncio.run(toolkit_r2.send_file(str(other)))
        copy_attempt = asyncio.run(toolkit_r1.send_file(p2))

    assert "成功发送 1 个文件" in first
    assert "成功发送 1 个文件" in second
    assert "已检测到同内容副本" in copy_attempt
    assert server.send_push.await_count == 2


def test_parallel_send_file_same_content_alias_only_one_delivered(tmp_path, monkeypatch):
    p1, p2 = _same_content_files(tmp_path)
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[dict] = []

    async def slow_push(message):
        calls.append(message)
        if not started.is_set():
            started.set()
            await release.wait()
        return 1

    server = _install_push_server(monkeypatch, send_push=AsyncMock(side_effect=slow_push))
    toolkit_a = SendFileToolkit(request_id="r-parallel", session_id="sess-parallel", channel_id="web")
    toolkit_b = SendFileToolkit(request_id="r-parallel", session_id="sess-parallel", channel_id="web")

    async def scenario():
        async def second_call():
            await asyncio.wait_for(started.wait(), timeout=10)
            result = await toolkit_b.send_file(p2, force=True)
            release.set()
            return result

        try:
            return await asyncio.wait_for(
                asyncio.gather(
                    toolkit_a.send_file(p1, force=True),
                    second_call(),
                ),
                timeout=10,
            )
        finally:
            release.set()

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        first_result, second_result = asyncio.run(scenario())
        assert "成功发送 1 个文件" in first_result
        assert "已检测到同内容副本" in second_result
        assert server.send_push.await_count == 1
        assert len(calls) == 1

        # 跨事件循环复用同一会话内容账本：threading.Lock 不应绑定 event loop 抛 RuntimeError。
        other = tmp_path / "other-module.bin"
        other.write_bytes(b"other-content-in-new-loop")
        third_result = asyncio.run(
            SendFileToolkit(
                request_id="r-parallel-loop-2", session_id="sess-parallel", channel_id="web"
            ).send_file(str(other))
        )
        assert "成功发送 1 个文件" in third_result
        assert server.send_push.await_count == 2


@pytest.mark.parametrize("failure_mode", ["zero", "exception"])
def test_inflight_reservation_released_on_failure(tmp_path, monkeypatch, failure_mode):
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender

    path = tmp_path / f"fail-{failure_mode}.pptx"
    path.write_bytes(b"fail-content")
    call_count = 0

    async def flaky_push(_message):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            if failure_mode == "zero":
                return 0
            raise RuntimeError("push failed")
        return 1

    server = _install_push_server(monkeypatch, send_push=AsyncMock(side_effect=flaky_push))
    session_id = f"sess-fail-{failure_mode}"
    toolkit = SendFileToolkit(
        request_id=f"r-fail-{failure_mode}", session_id=session_id, channel_id="web"
    )

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        first = asyncio.run(toolkit.send_file(str(path)))
        assert (sender._INFLIGHT_CONTENT_BY_SESSION.get(session_id) or {}) == {}
        assert sender._SENT_CONTENT_BY_SESSION.get(session_id) is None
        second = asyncio.run(toolkit.send_file(str(path)))

    assert "[ERROR]" in first
    assert "成功发送" in second
    assert server.send_push.await_count == 2


@pytest.mark.asyncio
async def test_content_fingerprint_request_id_matches_session_mirror(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
        reset_send_file_request_context,
        resolve_delivery_candidates,
        set_send_file_request_context,
    )

    p1, p2 = _same_content_files(tmp_path, payload=b"mirror-content")
    store: dict = {}
    session = types.SimpleNamespace(update_state=store.update, get_state=store.get)
    token = set_send_file_request_context(
        request_id="req-mirror-content",
        session_id="sess-mirror-content",
        channel_id="web",
        session=session,
    )
    reset_send_file_request_context(token)  # ContextVar 解绑，仅会话镜像可用
    _install_push_server(monkeypatch)
    toolkit = SendFileToolkit(
        request_id="req-mirror-content", session_id="sess-mirror-content", channel_id="web"
    )
    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        result = await toolkit.send_file(p1)
    assert "成功发送 1 个文件" in result
    assert await resolve_delivery_candidates([p1, p2], session=session) == []


def test_mixed_identity_skip_and_copy_skip_returns_terminal_result(tmp_path, monkeypatch):
    original = tmp_path / "a.pptx"
    copy = tmp_path / "a-copy.pptx"
    fresh = tmp_path / "d.pptx"
    fresh_copy = tmp_path / "d-copy.pptx"
    original.write_bytes(b"content-a")
    copy.write_bytes(b"content-a")
    fresh.write_bytes(b"content-d")
    fresh_copy.write_bytes(b"content-d")
    server = _install_push_server(monkeypatch)
    toolkit = SendFileToolkit(request_id="r-mixed", session_id="sess-mixed", channel_id="web")

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        first = asyncio.run(toolkit.send_file(str(original)))
        assert "成功发送 1 个文件" in first
        mixed = asyncio.run(toolkit.send_file([str(original), str(copy)], force=False))
        partial = asyncio.run(
            toolkit.send_file([str(original), str(fresh), str(fresh_copy)], force=False)
        )

    assert "[ERROR]" not in mixed
    payload = json.loads(mixed)
    assert payload["terminal"] is True
    assert "已在本次会话发送过" in payload["message"]
    assert "已检测到同内容副本，仅发送首份" in payload["message"]

    assert server.send_push.await_count == 2
    assert "[ERROR]" not in partial
    assert "成功发送 1 个文件" in partial
    assert "成功发送 2 个文件" not in partial
    assert "已在本次会话发送过" in partial
    assert "已检测到同内容副本，仅发送首份" in partial
    files = server.send_push.await_args_list[1].args[0]["payload"]["files"]
    assert [item["path"] for item in files] == [str(fresh)]


def test_copy_skip_notice_on_failed_push_allows_retry(tmp_path, monkeypatch):
    import os

    p1, p2 = _same_content_files(tmp_path, payload=b"failed-copy-content")
    server = _install_push_server(monkeypatch, send_push=AsyncMock(side_effect=[0, 1]))
    toolkit = SendFileToolkit(
        request_id="r-copy-push-fail", session_id="sess-copy-push-fail", channel_id="web"
    )

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        failed = asyncio.run(toolkit.send_file([p1, p2], force=True))
        retried = asyncio.run(toolkit.send_file(p1))

    assert "[ERROR]" in failed
    assert "无需重复调用" not in failed
    assert "已合并同内容副本" in failed
    assert "重试时只需发送" in failed
    assert os.path.basename(p1) in failed
    assert "成功发送 1 个文件" in retried
    assert server.send_push.await_count == 2


def test_missing_file_with_copy_skip_returns_neutral_error_notice(tmp_path, monkeypatch):
    original = tmp_path / "报告.docx"
    copy = tmp_path / "副本_报告.docx"
    missing = tmp_path / "尚未创建的报告.docx"
    payload = b"missing-copy-content"
    original.write_bytes(payload)
    copy.write_bytes(payload)
    server = _install_push_server(monkeypatch)
    toolkit = SendFileToolkit(
        request_id="r-missing-copy", session_id="sess-missing-copy", channel_id="web"
    )

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        first = asyncio.run(toolkit.send_file(str(original)))
        result = asyncio.run(toolkit.send_file([str(missing), str(copy)]))

    assert "成功发送 1 个文件" in first
    assert "已检测到同内容副本" not in result
    assert "无需重复调用" not in result
    assert "[ERROR]" in result
    assert "已合并同内容副本" in result
    assert "尚未创建的报告.docx" in result
    assert server.send_push.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["flash", "deep"])
@pytest.mark.parametrize("delivered", [0, 1])
async def test_parallel_skip_is_not_a_delivery_receipt(tmp_path, monkeypatch, mode, delivered):
    """同一请求内第二路被去重，只有第一路推送成功才能登记回执。"""
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs

    from jiuwenswarm.agents.harness.common.rails import deep_artifact_delivery_rail as delivery
    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import record_turn_artifacts
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender
    from jiuwenswarm.agents.harness.flash.rails.flash_artifact_delivery_rail import FlashArtifactDeliveryRail

    session_id, request_id = "parallel-guard", "request-guard"
    report = tmp_path / "report.pdf"
    report.write_bytes(b"report")
    path = str(report)
    started, release = asyncio.Event(), asyncio.Event()

    async def push(_message):
        started.set()
        await asyncio.wait_for(release.wait(), 10)
        return delivered

    server = _install_push_server(monkeypatch, send_push=AsyncMock(side_effect=push))
    monkeypatch.setattr(delivery, "_is_contract_governed", lambda: False)
    session = types.SimpleNamespace(get_session_id=lambda: session_id)
    ctx = types.SimpleNamespace(session=session, extra={}, inputs=types.SimpleNamespace(query="生成并发送报告"))
    guard = FlashArtifactDeliveryRail() if mode == "flash" else delivery.DeepArtifactDeliveryRail()
    await guard.before_invoke(ctx)
    record_turn_artifacts(ctx, "write_file", [path])
    state = guard._state(ctx)
    state.wanted = [path]

    async def send(call_id):
        toolkit = SendFileToolkit(request_id=request_id, session_id=session_id, channel_id="web")
        result = await toolkit.send_file(path)
        inputs = ToolCallInputs(
            tool_name="send_file_to_user", tool_call=types.SimpleNamespace(id=call_id),
            tool_args={"abs_file_path_list": [path]}, tool_result=result,
        )
        await guard.after_tool_call(types.SimpleNamespace(session=session, extra=dict(ctx.extra), inputs=inputs))
        return result

    token = sender.set_send_file_request_context(request_id=request_id, session_id=session_id, channel_id="web")
    try:
        with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
            first = asyncio.create_task(send("first"))
            try:
                await asyncio.wait_for(started.wait(), 10)
                skipped = await send("second")
                receipts_while_pending = dict(state.receipts)
            finally:
                release.set()
                await first
        assert "同内容副本" in skipped
        assert server.send_push.await_count == 1
        assert not receipts_while_pending
        await guard.after_invoke(ctx)
        if delivered:
            assert state.receipts and not state.undelivered and not state.notice
        else:
            assert not state.receipts
            assert state.undelivered == [{"path": path, "reason": "send_failed"}]
            assert path in state.notice
            assert await sender.resolve_delivery_candidates([path], session=session) == [path]
    finally:
        sender.reset_send_file_request_context(token)


@pytest.mark.asyncio
async def test_delivery_guard_checks_each_file_against_the_sending_request(tmp_path, monkeypatch):
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs

    from jiuwenswarm.agents.harness.common.rails import deep_artifact_delivery_rail as delivery
    from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import record_turn_artifacts
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender
    from jiuwenswarm.server.runtime.skill_turbo.execution_contract import capture_delivery

    sid = "partial-delivery"
    session = types.SimpleNamespace(get_session_id=lambda: sid)
    ctx = types.SimpleNamespace(session=session, extra={}, inputs=types.SimpleNamespace(query="交付报告"))
    guard = delivery.DeepArtifactDeliveryRail()
    await guard.before_invoke(ctx)
    monkeypatch.setattr(delivery, "_is_contract_governed", lambda: False)
    paths = [str(tmp_path / name) for name in ("sent.pdf", "failed.pdf", "missing.pdf")]
    for path in paths:
        with open(path, "wb") as stream:
            stream.write(path.encode())
    record_turn_artifacts(ctx, "write_file", paths)
    state = guard._state(ctx)
    state.wanted = paths
    token = sender.set_send_file_request_context(request_id="current", session_id=sid)
    try:
        # The capture describes all attempted files, but only the first transfer succeeded.
        receipt = await capture_delivery(paths[:2], sid)
        sent_version = delivery.file_version(paths[0])
        _mark_files_sent(sid, paths[:1], receipt, request_id="current", targets=("web",))
        previous = sender.set_send_file_request_context(request_id="other", session_id=sid)
        try:
            assert not sender.confirmed_delivery_versions(paths, session=session)
        finally:
            sender.reset_send_file_request_context(previous)
        assert not sender.confirmed_delivery_versions(paths, session=session, target_channels=["feishu"])
        (tmp_path / "sent.pdf").write_bytes(b"modified after push")
        inputs = ToolCallInputs(
            tool_name="send_file_to_user", tool_call=types.SimpleNamespace(id="batch"),
            tool_args=json.dumps({"abs_file_path_list": paths[:2], "target_channels": ["web"]}),
        )
        await guard.after_tool_call(types.SimpleNamespace(session=session, extra=ctx.extra, inputs=inputs))
        assert state.receipts == {delivery.path_key(paths[0]): sent_version}
        await guard.after_invoke(ctx)
        assert {row["path"]: row["reason"] for row in state.undelivered} == {
            paths[0]: "version_updated", paths[1]: "send_failed", paths[2]: "not_attempted",
        }
    finally:
        sender.reset_send_file_request_context(token)


@pytest.mark.asyncio
async def test_flash_recheck_edited_content_never_relaxes_same_request_send_gate(tmp_path, monkeypatch):
    """即使大小与修改时间相同也按摘要识别改稿，提醒不能授权二次投递。"""
    import os

    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender
    from jiuwenswarm.common import file_transfer_config

    sid = "flash-edit-same-request"
    path = tmp_path / "summary.md"
    path.write_bytes(b"first")
    files = [str(path)]
    session = types.SimpleNamespace(get_session_id=lambda: sid)
    server = _install_push_server(monkeypatch)
    monkeypatch.setattr(file_transfer_config, "get_file_transfer_config", lambda: types.SimpleNamespace(enabled=False))
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record", lambda *a, **k: None,
    )
    token = sender.set_send_file_request_context(request_id="same-request", session_id=sid, channel_id="web")
    try:
        toolkit = SendFileToolkit("same-request", sid, "web")
        await toolkit.send_file(files)
        stamp = path.stat()
        assert await sender.resolve_delivery_candidates(files, session=session, recheck_edits=frozenset(files)) == []
        path.write_bytes(b"final")
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert await sender.resolve_delivery_candidates(files, session=session) == []
        assert await sender.resolve_delivery_candidates(files, session=session, recheck_edits=frozenset(files)) == files
        assert "跳过重复投递" in await toolkit.send_file(files)
        assert server.send_push.await_count == 1
    finally:
        sender.reset_send_file_request_context(token)
        clear_sent_files_for_session(sid)
