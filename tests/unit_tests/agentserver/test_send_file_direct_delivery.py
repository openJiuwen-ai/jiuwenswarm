# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""send_file 系统直发入口与交付候选集（S3 终态宣告条款 D / J9）。"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
    _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION,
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
    import jiuwenswarm.agents.harness.common.tools.send_file_to_user as send_file_module

    token = set_send_file_request_context(
        request_id="req-direct", session_id=SESSION, channel_id="web"
    )
    _SENT_FILE_PATHS_BY_SESSION.pop(SESSION, None)
    _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.pop(SESSION, None)
    send_file_module._SENT_CONTENT_BY_SESSION.clear()
    send_file_module._INFLIGHT_CONTENT_BY_SESSION.clear()
    yield SESSION
    _SENT_FILE_PATHS_BY_SESSION.pop(SESSION, None)
    _SENT_FILE_DELIVERY_REQUESTS_BY_SESSION.pop(SESSION, None)
    send_file_module._SENT_CONTENT_BY_SESSION.clear()
    send_file_module._INFLIGHT_CONTENT_BY_SESSION.clear()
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
    rewritten = tmp_path / "rewritten.xlsx"
    rewritten.write_bytes(b"3")
    missing = tmp_path / "missing.pdf"
    pushed = [str(delivered), str(rewritten)]
    _mark_files_sent(send_state, pushed, await capture_delivery(pushed, send_state))
    rewritten.write_bytes(b"rewritten")  # 首推后被系统改写：同请求内不构成改版

    candidates = await resolve_delivery_candidates(
        [str(unsent), str(delivered), str(rewritten), str(missing), str(unsent)]
    )

    assert candidates == [str(unsent)]


@pytest.mark.asyncio
async def test_candidates_release_rewritten_file_across_requests(send_state, tmp_path) -> None:
    """跨请求的真实重生成：同请求闸不再命中，按版本三元组比对放行（S_30 不变量 3）。"""
    delivered = tmp_path / "report.pptx"
    delivered.write_bytes(b"v1")
    _mark_files_sent(send_state, [str(delivered)], await capture_delivery([str(delivered)], send_state))
    delivered.write_bytes(b"v2-regenerated")  # 推送后重新生成：算未推送的新版本

    # 模拟下一请求：换请求 id、会话不变。pytest-asyncio 下 fixture 建的 token
    # 不能在测试体内 reset——测试内顺序 set shadow，收尾 LIFO 自清。
    tokens = [
        set_send_file_request_context(
            request_id="req-direct-2", session_id=SESSION, channel_id="web"
        )
    ]
    try:
        candidates = await resolve_delivery_candidates([str(delivered)])
        assert candidates == [str(delivered)]

        # 内容未变的同版本跨请求仍不进候选集：在 req-direct-2 内登记 v2 版本，
        # 再换到 req-direct-3 解析——同请求闸不命中，版本比对命中排除。
        _mark_files_sent(
            send_state, [str(delivered)], await capture_delivery([str(delivered)], send_state)
        )
        tokens.append(
            set_send_file_request_context(
                request_id="req-direct-3", session_id=SESSION, channel_id="web"
            )
        )
        assert await resolve_delivery_candidates([str(delivered)]) == []
    finally:
        for token in reversed(tokens):
            reset_send_file_request_context(token)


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
async def test_delivery_candidates_exclude_same_content_copy_in_current_request(
    send_state, tmp_path
) -> None:
    original = tmp_path / "report.pptx"
    copy = tmp_path / "report-en.pptx"
    original.write_bytes(b"same-content-delivery")
    copy.write_bytes(b"same-content-delivery")
    _mark_files_sent(
        send_state, [str(original)], await capture_delivery([str(original)], send_state)
    )

    candidates = await resolve_delivery_candidates([str(original), str(copy)])

    assert candidates == []


@pytest.mark.asyncio
async def test_delivery_candidates_are_read_only_for_content_ledger(
    send_state, tmp_path
) -> None:
    import hashlib

    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender

    first = tmp_path / "readonly-first.pptx"
    second = tmp_path / "readonly-second.pptx"
    payload = b"readonly-content"
    first.write_bytes(payload)
    second.write_bytes(payload)
    fingerprint = (len(payload), hashlib.sha256(payload).hexdigest())

    candidates = await resolve_delivery_candidates([str(first), str(second)])
    assert candidates == [str(first)]
    assert not sender._INFLIGHT_CONTENT_BY_SESSION.get(send_state)
    assert not sender._SENT_CONTENT_BY_SESSION.get(send_state)

    sender._INFLIGHT_CONTENT_BY_SESSION[send_state] = {fingerprint: "req-direct"}
    candidates = await resolve_delivery_candidates([str(first), str(second)])
    assert candidates == []
    assert sender._INFLIGHT_CONTENT_BY_SESSION[send_state] == {fingerprint: "req-direct"}


@pytest.mark.asyncio
async def test_delivery_candidates_preserve_interleaved_request_content(
    send_state, tmp_path
) -> None:
    original = tmp_path / "interleaved-original.pptx"
    copy = tmp_path / "interleaved-copy.pptx"
    other = tmp_path / "interleaved-other.pptx"
    original.write_bytes(b"interleaved-candidate")
    copy.write_bytes(b"interleaved-candidate")
    other.write_bytes(b"other-candidate-content")
    _mark_files_sent(
        send_state, [str(original)], await capture_delivery([str(original)], send_state)
    )
    token = set_send_file_request_context(
        request_id="req-interleaved-2", session_id=SESSION, channel_id="web"
    )
    try:
        _mark_files_sent(
            send_state, [str(other)], await capture_delivery([str(other)], send_state)
        )
    finally:
        reset_send_file_request_context(token)

    assert await resolve_delivery_candidates([str(original), str(copy)]) == []


@pytest.mark.asyncio
async def test_delivery_candidates_collapse_same_content_candidates(
    send_state, tmp_path
) -> None:
    first = tmp_path / "报告.pptx"
    second = tmp_path / "report.pptx"
    first.write_bytes(b"same-content-candidates")
    second.write_bytes(b"same-content-candidates")

    candidates = await resolve_delivery_candidates([str(first), str(second)])

    assert candidates == [str(first)]


@pytest.mark.asyncio
async def test_delivery_candidates_exclude_inflight_same_content(
    send_state, tmp_path
) -> None:
    import hashlib

    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender

    original = tmp_path / "inflight-source.pptx"
    copy = tmp_path / "inflight-copy.pptx"
    payload = b"inflight-content"
    original.write_bytes(payload)
    copy.write_bytes(payload)
    fingerprint = (len(payload), hashlib.sha256(payload).hexdigest())
    sender._INFLIGHT_CONTENT_BY_SESSION.setdefault(send_state, {})[fingerprint] = "req-direct"

    candidates = await resolve_delivery_candidates([str(original), str(copy)])

    assert candidates == []
