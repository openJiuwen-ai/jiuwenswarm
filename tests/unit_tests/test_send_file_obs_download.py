# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""send_file enterprise OBS path + distributed honest failure."""

from __future__ import annotations

import asyncio
import sys
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
    SendFileToolkit,
    _SENT_FILE_PATHS_BY_SESSION,
    _partition_sent_files,
)


@pytest.fixture(autouse=True)
def _clear_dedup():
    import jiuwenswarm.agents.harness.common.tools.send_file_to_user as sender_module

    _SENT_FILE_PATHS_BY_SESSION.clear()
    sender_module._SENT_CONTENT_BY_SESSION.clear()
    sender_module._INFLIGHT_CONTENT_BY_SESSION.clear()
    yield
    _SENT_FILE_PATHS_BY_SESSION.clear()
    sender_module._SENT_CONTENT_BY_SESSION.clear()
    sender_module._INFLIGHT_CONTENT_BY_SESSION.clear()


@pytest.mark.parametrize("recording_fails", [False, True])
def test_send_file_obs_enterprise_writes_stream(tmp_path, monkeypatch, caplog, recording_fails):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_VIA_PUSH", raising=False)
    file_path = tmp_path / "out.docx"
    file_path.write_bytes(b"docx-bytes")

    toolkit = SendFileToolkit(
        request_id="r-obs",
        session_id="sess-obs",
        channel_id="web",
    )
    mock_session = MagicMock()
    mock_session.write_stream = AsyncMock()

    with (
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.execution_contract.record_delivery",
            new_callable=AsyncMock,
            side_effect=RuntimeError("delivery ledger unavailable") if recording_fails else None,
        ) as record_delivery,
        patch(
            "jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars.get_subagent_parent_session",
            return_value=mock_session,
        ),
        patch(
            "jiuwenswarm.channels.web.minio_upload.load_minio_upload_config",
            return_value=MagicMock(),
        ),
        patch(
            "jiuwenswarm.channels.web.minio_upload.upload_local_file_to_minio",
            return_value={
                "url": "http://127.0.0.1:9000/b/downloads/x_out.docx",
                "name": "out.docx",
                "size": 10,
            },
        ),
    ):
        result = asyncio.run(toolkit.send_file(str(file_path)))

    assert "对象存储" in result
    assert "[ERROR]" not in result
    assert "代理" in result
    assert "成功发送" not in result or "已上传" in result
    mock_session.write_stream.assert_awaited_once()
    call_arg = mock_session.write_stream.await_args.args[0]
    assert call_arg.type == "chat.file"
    assert call_arg.payload["event_type"] == "chat.file"
    assert call_arg.payload["files"][0]["url"].startswith("http")
    # Dedup marked
    new_paths, skipped = _partition_sent_files("sess-obs", [str(file_path)])
    assert new_paths == []
    assert skipped == [str(file_path)]
    assert record_delivery.await_count == 1
    assert record_delivery.await_args.args == ([str(file_path)], "sess-obs")
    assert record_delivery.await_args.kwargs['receipt'].files[0]['path'] == str(file_path)
    if recording_fails:
        assert "delivery ledger unavailable" in caplog.text


@pytest.mark.parametrize("recording_fails", [False, True])
def test_distributed_partial_success_keeps_delivery_and_dedup(tmp_path, monkeypatch, caplog, recording_fails):
    from jiuwenswarm.server import file_transfer_manager

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_VIA_PUSH", raising=False)
    sent = tmp_path / "sent.bin"
    failed = tmp_path / "failed.bin"
    sent.write_bytes(b"delivered")
    failed.write_bytes(b"not delivered")
    toolkit = SendFileToolkit(request_id="r-partial", session_id="sess-partial", channel_id="web")
    manager = MagicMock()
    manager.send_file = AsyncMock(side_effect=[
        {"success": True, "transfer_id": "transfer-sent"},
        {"success": False, "error": "transport unavailable"},
    ])
    with (
        patch(
            "jiuwenswarm.common.file_transfer_config.get_file_transfer_config",
            return_value=types.SimpleNamespace(enabled=True),
        ),
        patch.object(file_transfer_manager, "get_file_transfer_manager", return_value=manager),
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.execution_contract.record_delivery",
            new_callable=AsyncMock,
            side_effect=RuntimeError("delivery ledger unavailable") if recording_fails else None,
        ) as record_delivery,
    ):
        result = asyncio.run(toolkit.send_file([str(sent), str(failed)]))
        repeated = asyncio.run(toolkit.send_file(str(sent)))

    assert "成功发送 1 个文件" in result
    assert "发送失败 1 个文件" in result
    assert "transport unavailable" in result
    assert "跳过重复投递" in repeated
    assert manager.send_file.await_count == 2
    assert record_delivery.await_count == 2
    assert all(call.args == ([str(sent)], "sess-partial") for call in record_delivery.await_args_list)
    assert record_delivery.await_args_list[0].kwargs['receipt'] is record_delivery.await_args_list[1].kwargs['receipt']
    assert _partition_sent_files("sess-partial", [str(sent), str(failed)]) == ([str(failed)], [str(sent)])
    if recording_fails:
        assert "delivery ledger unavailable" in caplog.text


def test_send_file_obs_skipped_when_personal(tmp_path, monkeypatch):
    """Personal edition must keep send_push local path (no MinIO)."""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_VIA_PUSH", raising=False)
    file_path = tmp_path / "local.txt"
    file_path.write_text("hi", encoding="utf-8")

    toolkit = SendFileToolkit(
        request_id="r-p",
        session_id="sess-p",
        channel_id="web",
    )
    mock_server = MagicMock()
    mock_server.send_push = AsyncMock(return_value=1)

    class _Fake:
        @staticmethod
        def get_instance():
            return mock_server

    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.server.agent_ws_server",
        types.SimpleNamespace(AgentWebSocketServer=_Fake),
    )

    upload = MagicMock()
    with (
        patch(
            "jiuwenswarm.channels.web.minio_upload.upload_local_file_to_minio",
            upload,
        ),
        patch(
            "jiuwenswarm.server.runtime.session.session_history.append_history_record",
        ),
    ):
        result = asyncio.run(toolkit.send_file(str(file_path)))

    assert "成功发送" in result
    upload.assert_not_called()
    assert mock_server.send_push.await_count == 1


def test_distributed_fails_when_delivered_zero(tmp_path, monkeypatch):
    from jiuwenswarm.common.file_transfer_config import FileTransferConfig
    from jiuwenswarm.server.file_transfer_manager import FileTransferManager

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_VIA_PUSH", raising=False)
    file_path = tmp_path / "big.bin"
    file_path.write_bytes(b"0123456789")

    toolkit = SendFileToolkit(
        request_id="r-d",
        session_id="sess-d",
        channel_id="web",
    )
    mock_server = MagicMock()
    mock_server.send_push = AsyncMock(return_value=0)

    class _Fake:
        @staticmethod
        def get_instance():
            return mock_server

    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.server.agent_ws_server",
        types.SimpleNamespace(AgentWebSocketServer=_Fake),
    )

    ft_cfg = MagicMock()
    ft_cfg.enabled = True
    manager = FileTransferManager(FileTransferConfig(enabled=True, received_files_dir=str(tmp_path / "received")))

    with (
        patch(
            "jiuwenswarm.common.file_transfer_config.get_file_transfer_config",
            return_value=ft_cfg,
        ),
        patch("jiuwenswarm.server.file_transfer_manager.get_file_transfer_manager", return_value=manager),
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.execution_contract.record_delivery",
            new_callable=AsyncMock,
        ) as record_delivery,
    ):
        result = asyncio.run(toolkit.send_file(str(file_path)))

    assert "发送失败" in result or "失败" in result
    assert "分布式发送成功" not in result
    assert "成功发送" not in result
    # Must not mark dedup on failure
    new_paths, skipped = _partition_sent_files("sess-d", [str(file_path)])
    assert new_paths == [str(file_path)]
    assert skipped == []
    record_delivery.assert_not_awaited()


def test_obs_branch_collapses_same_content_alias_before_upload(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_VIA_PUSH", raising=False)
    original = tmp_path / "年度报告.docx"
    copy = tmp_path / "annual-report.docx"
    original.write_bytes(b"same-docx-bytes")
    copy.write_bytes(b"same-docx-bytes")
    toolkit = SendFileToolkit(
        request_id="r-obs-copy", session_id="sess-obs-copy", channel_id="web"
    )
    mock_session = MagicMock()
    mock_session.write_stream = AsyncMock()
    upload = MagicMock(
        return_value={
            "url": "http://127.0.0.1:9000/b/downloads/x_out.docx",
            "name": "out.docx",
            "size": 10,
        }
    )

    with (
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.execution_contract.record_delivery",
            new_callable=AsyncMock,
        ),
        patch(
            "jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars.get_subagent_parent_session",
            return_value=mock_session,
        ),
        patch(
            "jiuwenswarm.channels.web.minio_upload.load_minio_upload_config",
            return_value=MagicMock(),
        ),
        patch(
            "jiuwenswarm.channels.web.minio_upload.upload_local_file_to_minio",
            upload,
        ),
    ):
        result = asyncio.run(toolkit.send_file([str(original), str(copy)], force=True))

    assert "已上传 1 个文件" in result
    assert "已检测到同内容副本，仅发送首份" in result
    assert upload.call_count == 1
    mock_session.write_stream.assert_awaited_once()
    payload = mock_session.write_stream.await_args.args[0].payload
    assert len(payload["files"]) == 1


def test_distributed_branch_collapses_same_content_alias_before_send(tmp_path, monkeypatch):
    from jiuwenswarm.server import file_transfer_manager

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_VIA_PUSH", raising=False)
    original = tmp_path / "报告.bin"
    copy = tmp_path / "report.bin"
    original.write_bytes(b"same-distributed-bytes")
    copy.write_bytes(b"same-distributed-bytes")
    toolkit = SendFileToolkit(
        request_id="r-dist-copy", session_id="sess-dist-copy", channel_id="web"
    )
    manager = MagicMock()
    manager.send_file = AsyncMock(
        return_value={"success": True, "transfer_id": "transfer-copy"}
    )

    with (
        patch(
            "jiuwenswarm.common.file_transfer_config.get_file_transfer_config",
            return_value=types.SimpleNamespace(enabled=True),
        ),
        patch.object(file_transfer_manager, "get_file_transfer_manager", return_value=manager),
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.execution_contract.record_delivery",
            new_callable=AsyncMock,
        ),
    ):
        result = asyncio.run(toolkit.send_file([str(original), str(copy)], force=True))

    assert "成功发送 1 个文件" in result
    assert "已检测到同内容副本，仅发送首份" in result
    assert manager.send_file.await_count == 1
    assert manager.send_file.await_args.kwargs["file_path"] == str(original)


def test_obs_copy_skip_notice_on_write_stream_failure_allows_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_VIA_PUSH", raising=False)
    original = tmp_path / "年度报告.docx"
    copy = tmp_path / "annual-report.docx"
    original.write_bytes(b"same-obs-fail-bytes")
    copy.write_bytes(b"same-obs-fail-bytes")
    toolkit = SendFileToolkit(
        request_id="r-obs-copy-fail", session_id="sess-obs-copy-fail", channel_id="web"
    )
    mock_session = MagicMock()
    mock_session.write_stream = AsyncMock(side_effect=[RuntimeError("stream down"), None])
    upload = MagicMock(
        return_value={
            "url": "http://127.0.0.1:9000/b/downloads/x_annual.docx",
            "name": "annual-report.docx",
            "size": 10,
        }
    )

    with (
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.execution_contract.record_delivery",
            new_callable=AsyncMock,
        ),
        patch(
            "jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars.get_subagent_parent_session",
            return_value=mock_session,
        ),
        patch(
            "jiuwenswarm.channels.web.minio_upload.load_minio_upload_config",
            return_value=MagicMock(),
        ),
        patch(
            "jiuwenswarm.channels.web.minio_upload.upload_local_file_to_minio",
            upload,
        ),
    ):
        failed = asyncio.run(toolkit.send_file([str(original), str(copy)], force=True))
        retried = asyncio.run(toolkit.send_file(str(original)))

    assert "[ERROR]" in failed
    assert "无需重复调用" not in failed
    assert "已合并同内容副本" in failed
    assert "重试时只需发送" in failed
    assert original.name in failed
    assert "已上传 1 个文件" in retried
    assert upload.call_count == 2
    mock_session.write_stream.assert_awaited()
    assert mock_session.write_stream.await_count == 2


def test_distributed_partial_failure_releases_inflight_for_retry(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sender
    from jiuwenswarm.server import file_transfer_manager

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_VIA_PUSH", raising=False)
    first = tmp_path / "partial-first.bin"
    second = tmp_path / "partial-second.bin"
    first.write_bytes(b"partial-first-content")
    second.write_bytes(b"partial-second-content")
    toolkit = SendFileToolkit(
        request_id="r-partial-inflight",
        session_id="sess-partial-inflight",
        channel_id="web",
    )
    manager = MagicMock()
    manager.send_file = AsyncMock(
        side_effect=[
            {"success": True, "transfer_id": "transfer-first"},
            {"success": False, "error": "transport unavailable"},
            {"success": True, "transfer_id": "transfer-retry"},
        ]
    )

    with (
        patch(
            "jiuwenswarm.common.file_transfer_config.get_file_transfer_config",
            return_value=types.SimpleNamespace(enabled=True),
        ),
        patch.object(file_transfer_manager, "get_file_transfer_manager", return_value=manager),
        patch(
            "jiuwenswarm.server.runtime.skill_turbo.execution_contract.record_delivery",
            new_callable=AsyncMock,
        ),
    ):
        failed = asyncio.run(toolkit.send_file([str(first), str(second)]))
        assert not sender._INFLIGHT_CONTENT_BY_SESSION.get("sess-partial-inflight")
        retried = asyncio.run(toolkit.send_file(str(second)))

    assert "成功发送 1 个文件" in failed
    assert "发送失败 1 个文件" in failed
    assert "成功发送 1 个文件" in retried
    assert manager.send_file.await_count == 3
