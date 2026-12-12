# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""send_file 系统直发入口与交付候选集（S3 终态宣告条款 D / J9）。"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
    _SENT_FILE_PATHS_BY_SESSION,
    SendFileToolkit,
    _mark_files_sent,
    get_send_file_request_context,
    reset_send_file_request_context,
    resolve_delivery_candidates,
    send_files_directly,
    set_send_file_request_context,
)
from jiuwenswarm.server.runtime.skill_turbo.execution_contract import capture_delivery

SESSION = "sess-direct"


@pytest.fixture
def send_state():
    token = set_send_file_request_context(
        request_id="req-direct", session_id=SESSION, channel_id="web"
    )
    _SENT_FILE_PATHS_BY_SESSION.pop(SESSION, None)
    yield SESSION
    _SENT_FILE_PATHS_BY_SESSION.pop(SESSION, None)
    reset_send_file_request_context(token)


@pytest.mark.asyncio
async def test_direct_send_refuses_without_request_context(monkeypatch) -> None:
    calls: list[list[str]] = []

    async def _unexpected(self, paths, **kwargs):
        calls.append(list(paths))
        return "不应被调用"

    monkeypatch.setattr(SendFileToolkit, "send_file", _unexpected)

    result = await send_files_directly(["report.pptx"])

    assert result.sent == []
    assert calls == []
    assert "未绑定" in result.detail


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_id", "targets", "expected_confirmed"),
    [
        ("req-direct", (), True),
        ("req-direct", ("web",), True),
        ("req-direct", ("feishu",), False),
        ("old-request", (), False),
    ],
)
async def test_conversation_only_requires_current_target_receipt(
    send_state, tmp_path, monkeypatch, request_id, targets, expected_confirmed,
) -> None:
    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import _partition_sent_files

    file = tmp_path / "delivery.txt"
    file.write_text("content", encoding="utf-8")
    path = str(file)
    receipt = await capture_delivery([path], send_state)
    current = replace(receipt, request_id="req-direct", channel_id="web")
    previous = replace(current, request_id=request_id, target_channels=targets)
    _mark_files_sent(send_state, [path], previous)
    session = SimpleNamespace(get_session_id=lambda: send_state)
    calls = []

    async def fake_send(self, paths):
        calls.extend(paths)
        fresh, duplicate = _partition_sent_files(send_state, paths, current)
        assert fresh == [path] and duplicate == []
        _mark_files_sent(send_state, fresh, current)
        return "sent"

    monkeypatch.setattr(SendFileToolkit, "send_file", fake_send)
    result = await send_files_directly([path], session=session, conversation_only=True)
    assert result.confirmed == ([path] if expected_confirmed else [])
    assert result.sent == calls == ([] if expected_confirmed else [path])


@pytest.mark.asyncio
@pytest.mark.parametrize("overwritten", [False, True])
async def test_conversation_only_skips_an_unconfirmed_attempt_for_the_same_version(
    send_state, tmp_path, monkeypatch, overwritten,
) -> None:
    from jiuwenswarm.agents.harness.common.rails import turn_finalizer_rail

    file = tmp_path / "delivery.txt"
    file.write_text("original version", encoding="utf-8")
    path = str(file)
    receipt = await capture_delivery([path], send_state)
    writes = SimpleNamespace(request_id="req-direct", attempted={path: receipt.files[0]}, channel_id="web", receipts=None)
    monkeypatch.setattr(turn_finalizer_rail, "active_attachment_writes", lambda _: writes)
    if overwritten:
        file.write_text("new version", encoding="utf-8")
    session = SimpleNamespace(get_session_id=lambda: send_state)
    calls = []

    async def fake_send(self, paths):
        calls.extend(paths)
        return "[ERROR]: no delivery"

    monkeypatch.setattr(SendFileToolkit, "send_file", fake_send)
    result = await send_files_directly([path], session=session, conversation_only=True)

    assert calls == ([path] if overwritten else [])
    assert result.sent == result.confirmed == []


@pytest.mark.asyncio
@pytest.mark.parametrize("expected_request_id", ["req-direct", "old-request"])
async def test_conversation_only_does_not_push_without_current_route_and_permission(
    send_state, tmp_path, monkeypatch, expected_request_id,
) -> None:
    file = tmp_path / "delivery.txt"
    file.write_text("original version", encoding="utf-8")
    session = SimpleNamespace(get_session_id=lambda: send_state)
    checks = []

    async def deny(paths, channel_id):
        checks.append((paths, channel_id))
        return False

    async def unexpected_send(self, paths):
        pytest.fail("Unapproved attachment was sent")

    monkeypatch.setattr(SendFileToolkit, "send_file", unexpected_send)
    result = await send_files_directly(
        [str(file)], session=session, conversation_only=True,
        expected_request_id=expected_request_id, authorize=deny,
    )

    assert result.sent == result.confirmed == []
    assert checks == ([([str(file)], "web")] if expected_request_id == "req-direct" else [])


@pytest.mark.asyncio
async def test_direct_send_reports_only_newly_delivered_paths(send_state, tmp_path, monkeypatch) -> None:
    fresh = str(tmp_path / "a.pptx")
    Path(fresh).write_bytes(b"a")
    duplicate = str(tmp_path / "b.docx")
    Path(duplicate).write_bytes(b"b")
    _mark_files_sent(send_state, [duplicate], await capture_delivery([duplicate], send_state))

    async def _fake_send(self, paths, **kwargs):
        # 与真实实现一致：投递成功的文件才登记去重表，同版本重复的不再登记。
        _mark_files_sent(send_state, [fresh], await capture_delivery([fresh], send_state))
        return "成功发送 1 个文件"

    monkeypatch.setattr(SendFileToolkit, "send_file", _fake_send)

    result = await send_files_directly([fresh, duplicate])

    assert result.sent == [fresh]
    assert result.detail == "成功发送 1 个文件"


@pytest.mark.asyncio
async def test_candidates_exclude_delivered_version_and_missing_files(send_state, tmp_path) -> None:
    unsent = tmp_path / "unsent.pptx"
    unsent.write_bytes(b"1")
    delivered = tmp_path / "delivered.docx"
    delivered.write_bytes(b"2")
    regenerated = tmp_path / "regenerated.xlsx"
    regenerated.write_bytes(b"3")
    missing = tmp_path / "missing.pdf"
    pushed = [str(delivered), str(regenerated)]
    _mark_files_sent(send_state, pushed, await capture_delivery(pushed, send_state))
    regenerated.write_bytes(b"regenerated")  # 推送后重新生成：算未推送的新版本

    candidates = await resolve_delivery_candidates(
        [str(unsent), str(delivered), str(regenerated), str(missing), str(unsent)]
    )

    assert candidates == [str(unsent), str(regenerated)]


@pytest.mark.asyncio
async def test_direct_send_uses_route_mirrored_in_session(tmp_path, monkeypatch) -> None:
    """回合任务读不到请求级 ContextVar 时，用适配层写进会话态的路由镜像直发。"""
    report = str(tmp_path / "mirror.pptx")
    Path(report).write_bytes(b"mirror")
    store: dict = {}
    session = SimpleNamespace(update_state=store.update, get_state=store.get)
    token = set_send_file_request_context(
        request_id="req-mirror", session_id=SESSION, channel_id="web", session=session,
    )
    reset_send_file_request_context(token)  # 请求任务的上下文绑定对回合不可见
    sent_paths: list[list[str]] = []

    async def _fake_send(self, paths, **kwargs):
        _mark_files_sent(SESSION, list(paths), await capture_delivery(list(paths), SESSION))
        sent_paths.append(list(paths))
        return "成功发送 1 个文件"

    monkeypatch.setattr(SendFileToolkit, "send_file", _fake_send)
    _SENT_FILE_PATHS_BY_SESSION.pop(SESSION, None)
    try:
        result = await send_files_directly([report], session=session)

        assert result.sent == [report]
        assert sent_paths == [[report]]
        assert get_send_file_request_context() is None  # 临时绑定只在直发期间有效
        # 既没有上下文也没有镜像（或镜像的会话不是本回合的会话）：仍然拒绝直发。
        refused = await send_files_directly([str(tmp_path / "other.pptx")], session=SimpleNamespace())
        assert refused.sent == []
    finally:
        _SENT_FILE_PATHS_BY_SESSION.pop(SESSION, None)


@pytest.mark.asyncio
async def test_direct_send_binds_stream_session_for_obs(send_state, monkeypatch) -> None:
    """企业版 OBS 分支需要 write_stream：直发期间把回合 session 绑成流式通道。"""
    from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
        get_subagent_parent_session,
    )

    seen: list[object] = []

    async def _fake_send(self, paths, **kwargs):
        seen.append(get_subagent_parent_session())
        return "成功发送 1 个文件"

    monkeypatch.setattr(SendFileToolkit, "send_file", _fake_send)
    session = SimpleNamespace()

    result = await send_files_directly(["report.pptx"], session=session)

    assert result.detail == "成功发送 1 个文件"
    assert seen == [session]
    assert get_subagent_parent_session() is None  # 直发结束后恢复


@pytest.mark.asyncio
async def test_candidates_use_route_mirrored_in_session(tmp_path) -> None:
    """回合任务读不到请求级上下文时，候选集也要按会话态镜像的真实会话 id 去重。"""
    report = tmp_path / "mirrored.pptx"
    report.write_bytes(b"mirror")
    store: dict = {}
    session = SimpleNamespace(update_state=store.update, get_state=store.get)
    token = set_send_file_request_context(
        request_id="req-mirror", session_id=SESSION, channel_id="web", session=session
    )
    reset_send_file_request_context(token)  # 请求上下文对回合不可见，只剩会话镜像
    _SENT_FILE_PATHS_BY_SESSION.pop(SESSION, None)
    try:
        _mark_files_sent(SESSION, [str(report)], await capture_delivery([str(report)], SESSION))

        assert await resolve_delivery_candidates([str(report)], session=session) == []
    finally:
        _SENT_FILE_PATHS_BY_SESSION.pop(SESSION, None)


@pytest.mark.asyncio
async def test_direct_send_uses_request_route_and_dedups_same_version(
    send_state, tmp_path, monkeypatch
) -> None:
    report = str(tmp_path / "report.pptx")
    Path(report).write_bytes(b"ppt")
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_VIA_PUSH", raising=False)
    mock_server = SimpleNamespace(send_push=AsyncMock(return_value=1))
    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.server.agent_ws_server",
        SimpleNamespace(AgentWebSocketServer=SimpleNamespace(get_instance=lambda: mock_server)),
    )

    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        first = await send_files_directly([report])
        second = await send_files_directly([report])

    assert first.sent == [report]
    assert second.sent == []  # 同一文件版本至多推送一次
    assert mock_server.send_push.await_count == 1
    pushed = mock_server.send_push.await_args.args[0]
    assert pushed["payload"]["event_type"] == "chat.file"
    assert pushed["request_id"] == "req-direct"  # 路由取自请求级上下文
    assert pushed["session_id"] == SESSION


@pytest.mark.asyncio
async def test_registered_send_requires_conversation_route(send_state):
    invoke = AsyncMock()
    result = await send_files_directly(["report.txt"], invoke=invoke)
    assert not result.sent and "当前会话" in result.detail
    invoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_resolved_alias_matches_readable_version_and_receipt(send_state, tmp_path, monkeypatch):
    report = tmp_path / "report.txt"
    report.write_text("version")
    (tmp_path / "folder").mkdir()
    alias = str(tmp_path / "folder" / ".." / report.name)
    server = SimpleNamespace(send_push=AsyncMock(return_value=1))
    monkeypatch.setitem(sys.modules, "jiuwenswarm.server.agent_ws_server",
                        SimpleNamespace(AgentWebSocketServer=SimpleNamespace(get_instance=lambda: server)))
    session = SimpleNamespace(get_session_id=lambda: send_state)
    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        sent = await send_files_directly([alias], session=session, conversation_only=True)
        seen = await send_files_directly([alias], session=session, conversation_only=True)
    assert sent.sent == seen.confirmed == [str(report)]
    assert server.send_push.await_count == 1


@pytest.mark.asyncio
async def test_model_send_skips_only_file_without_readable_version(send_state, tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.rails import turn_finalizer_rail
    from jiuwenswarm.agents.harness.common.rails.explicit_attachment_delivery import ExplicitAttachmentWrites
    from jiuwenswarm.server.runtime.skill_turbo import execution_contract

    valid, unavailable = tmp_path / "ok.txt", tmp_path / "denied.txt"
    for path in [valid, unavailable]:
        path.write_text("report")
    writes = ExplicitAttachmentWrites("ok.txt", tmp_path, "req-direct", required={valid.name}, channel_id="web")
    writes.receipts = SimpleNamespace(push=AsyncMock(return_value=([str(valid)], False)))
    monkeypatch.setattr(turn_finalizer_rail, "active_attachment_writes", lambda sid: writes)
    original = execution_contract._file_record

    def capture(path):
        if path == unavailable:
            raise PermissionError
        return original(path)

    monkeypatch.setattr(execution_contract, "_file_record", capture)
    with patch("jiuwenswarm.server.runtime.session.session_history.append_history_record"):
        result = await SendFileToolkit("", "", "").send_file([str(unavailable), str(valid)])
    assert "成功发送 1" in result and "denied.txt" in result
    assert [item["path"] for item in writes.receipts.push.await_args.args[2]] == [str(valid)]
