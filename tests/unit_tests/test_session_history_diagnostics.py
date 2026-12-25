# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Keep stable public history failures and their internal storage diagnostics."""

import logging
import traceback
from types import SimpleNamespace

import pytest

from jiuwenswarm.server.runtime.session import session_history_ops as ops


@pytest.mark.parametrize("operation", ["read", "append"])
@pytest.mark.asyncio
async def test_history_io_failure_logs_cause_without_exposing_it_to_caller(monkeypatch, caplog, operation):
    cause = PermissionError("controlled private storage path")

    def fail(*_args, **_kwargs):
        raise cause

    if operation == "read":
        monkeypatch.setattr(ops, "use_legacy_history_json", lambda: False)
        monkeypatch.setattr(ops, "read_history_cursor_page", fail)
    else:
        monkeypatch.setattr(ops, "enqueue_platform_history_commit", fail)
        prepared = SimpleNamespace(session_id="diagnostic-test")
    with caplog.at_level(logging.WARNING, logger=ops.__name__):
        with pytest.raises(ops.SessionHistoryError) as caught:
            if operation == "read":
                ops.read_session_messages("diagnostic-test", 10, None)
            else:
                await ops.commit_session_message(prepared, "key", "fingerprint", False)
    assert caught.value.code == "HISTORY_IO_FAILED"
    assert "private storage" not in str(caught.value)
    assert caught.value.__suppress_context__
    assert caught.value.__cause__ is None
    assert "private storage" not in "".join(traceback.format_exception(caught.value))
    record = next(record for record in caplog.records if record.name == ops.__name__)
    assert record.getMessage() == f"Session history {operation} failed: session_id=diagnostic-test"
    # The logging sanitizer formats the traceback and clears exc_info before
    # handing the record to downstream handlers.
    assert "PermissionError: controlled private storage path" in record.exc_text
    assert "Traceback" in record.exc_text
    assert "controlled private storage path" in caplog.text
