# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Log collection helpers: recency filter, newest-copy choice and the budget."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from jiuwenswarm.common import paths
from user_feedback import logs

NOW = datetime(2026, 12, 18, 12, 0, 0)
CUTOFF_TEXT = "2026-12-18 00:00:00"


def _write(path: Path, data: bytes, mtime: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


@pytest.fixture(name="host_directories", autouse=True)
def host_directories_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the host's log directories into the test directory.

    The plugin asks ``common.paths`` where the host writes its logs; without
    this a test would read the logs of the machine it runs on.
    """

    home = tmp_path / "home"
    monkeypatch.setattr(paths, "get_user_workspace_dir", lambda: home)
    monkeypatch.delenv(logs.WORKER_LOG_ENV, raising=False)
    monkeypatch.delenv("AGENTOS_GATEWAY_LOG_DIR", raising=False)
    return home


def test_newest_existing_skips_empty_and_prefers_latest_mtime(tmp_path: Path) -> None:
    _name, function, file_name, legacy = logs.LOG_GROUPS[0]
    candidates = logs.log_candidates(tmp_path, function, file_name, legacy)
    old = tmp_path / "logs" / "agent" / "agent_server.log"
    live = tmp_path / "logs" / "agent_server.log"
    _write(old, b"old copy", 1_000)
    _write(live, b"live copy", 2_000)
    assert logs.newest_existing(candidates) == live

    # A freshly truncated active log loses to the older copy that has content.
    _write(live, b"", 3_000)
    assert logs.newest_existing(candidates) == old


def test_filter_recent_lines_keeps_new_records_and_their_continuations() -> None:
    data = b"\n".join(
        [
            b"2026-12-17 23:59:59.001 INFO old: dropped",
            b"Traceback continues the old record: dropped",
            b"2026-12-18 00:00:00.000 INFO boundary: kept",
            b"Traceback continues the new record: kept",
            b'{"event_id":"x","log_level":"INFO","timestamp":"2026-12-17T23:00:00","message":"old json"}',
            b'{"event_id":"y","log_level":"INFO","timestamp":"2026-12-18T01:00:00","message":"new json"}',
        ]
    )
    kept = logs.filter_recent_lines(data, CUTOFF_TEXT)
    assert b"dropped" not in kept
    assert b"boundary: kept" in kept
    assert b"continues the new record: kept" in kept
    assert b"new json" in kept
    assert b"old json" not in kept


def test_collect_logs_reads_the_logs_where_the_host_writes_them(tmp_path: Path, host_directories: Path) -> None:
    # One directory per service, as common.paths reports them.
    _write(host_directories / "logs" / "server" / "agent_server.log", b"2026-12-18 11:00:00.0 server")
    _write(host_directories / "logs" / "gateway" / "gateway.log", b"2026-12-18 11:00:00.0 gateway")
    _write(host_directories / "logs" / "worker" / "jiuwen.log", b"2026-12-18 11:00:00.0 core")
    _write(host_directories / "logs" / "worker" / "runner.log", b"2026-12-18 11:00:00.0 runner")
    # Service logs of other kinds and the runtime log stay out of the report, and so
    # does llm.log: a failed model call is logged there with the whole request.
    _write(host_directories / "logs" / "server" / "permissions.log", b"2026-12-18 11:00:00.0 permissions")
    _write(host_directories / "logs" / "runtime" / "openjiuwen_runtime.log", b"2026-12-18 11:00:00.0 private")
    _write(
        host_directories / "logs" / "worker" / "llm.log",
        b'{"event_type":"llm_call_error","timestamp":"2026-12-18T11:00:00","messages":[{"role":"user","content":"private"}]}',
    )

    collected = logs.collect_logs(host_directories, now=NOW)
    assert collected == [
        ("agent_server.log", b"2026-12-18 11:00:00.0 server"),
        ("gateway.log", b"2026-12-18 11:00:00.0 gateway"),
        ("jiuwen.log", b"2026-12-18 11:00:00.0 core"),
        ("runner.log", b"2026-12-18 11:00:00.0 runner"),
    ]


def test_the_newest_copy_wins_whatever_layout_it_is_in(tmp_path: Path, host_directories: Path) -> None:
    current = host_directories / "logs" / "server" / "agent_server.log"
    earlier = host_directories / "logs" / "agent_server.log"
    _write(current, b"2026-12-18 11:00:00.0 current layout", 1_000)
    _write(earlier, b"2026-12-18 11:00:00.0 earlier layout", 2_000)
    assert logs.collect_logs(host_directories, now=NOW) == [("agent_server.log", b"2026-12-18 11:00:00.0 earlier layout")]

    _write(current, b"2026-12-18 11:00:00.0 current layout", 3_000)
    assert logs.collect_logs(host_directories, now=NOW) == [("agent_server.log", b"2026-12-18 11:00:00.0 current layout")]


def test_a_log_directory_moved_by_configuration_is_used(tmp_path: Path, host_directories: Path, monkeypatch) -> None:
    # config.yaml can move a service's logs out of the data directory.
    moved = tmp_path / "moved-logs"
    monkeypatch.setattr(paths, "get_server_logs_dir", lambda: moved)
    _write(moved / "agent_server.log", b"2026-12-18 11:00:00.0 moved")
    _write(host_directories / "logs" / "server" / "agent_server.log", b"2026-12-18 11:00:00.0 default place")

    assert logs.collect_logs(host_directories, now=NOW) == [("agent_server.log", b"2026-12-18 11:00:00.0 moved")]


def test_a_host_without_the_directory_functions_uses_earlier_layouts(
    tmp_path: Path, host_directories: Path, monkeypatch
) -> None:
    for _name, function, _file_name, _legacy in logs.LOG_GROUPS:
        monkeypatch.delattr(paths, function, raising=False)
    monkeypatch.delattr(paths, "get_run_dir", raising=False)
    monkeypatch.delattr(paths, "get_worker_output_logs_dir", raising=False)
    _write(host_directories / "logs" / "agent_server.log", b"2026-12-18 11:00:00.0 earlier layout")
    _write(host_directories / "logs" / "core" / "jiuwen.log", b"2026-12-18 11:00:00.0 core")

    assert logs.collect_logs(host_directories, now=NOW) == [
        ("agent_server.log", b"2026-12-18 11:00:00.0 earlier layout"),
        ("jiuwen.log", b"2026-12-18 11:00:00.0 core"),
    ]


def test_a_directory_the_host_cannot_report_falls_back_to_earlier_layouts(
    tmp_path: Path, host_directories: Path, monkeypatch
) -> None:
    def broken() -> Path:
        raise OSError("logging settings cannot be read")

    monkeypatch.setattr(paths, "get_server_logs_dir", broken)
    _write(host_directories / "logs" / "agent_server.log", b"2026-12-18 11:00:00.0 earlier layout")
    assert logs.collect_logs(host_directories, now=NOW) == [("agent_server.log", b"2026-12-18 11:00:00.0 earlier layout")]


def test_collect_logs_follows_priority_and_the_size_budget(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(logs, "MAX_TOTAL_BYTES", 300)
    _write(tmp_path / "logs" / "agent_server.log", b"2026-12-18 11:00:00.0 A" + b"a" * 200)
    _write(tmp_path / "logs" / "gateway.log", b"2026-12-18 11:00:00.0 B" + b"b" * 200)
    _write(tmp_path / "logs" / "runner.log", b"2026-12-18 11:00:00.0 C" + b"c" * 200)

    collected = logs.collect_logs(tmp_path, now=NOW)
    # Service logs come first; once the budget is used up later groups are skipped.
    assert [name for name, _data in collected] == ["agent_server.log", "gateway.log"]
    assert sum(len(data) for _name, data in collected) <= 300


def test_log_budget_matches_the_design(tmp_path: Path) -> None:
    # One file up to 10MB, all files together up to 60MB.
    assert logs.MAX_FILE_BYTES == 10 * 1024 * 1024
    assert logs.MAX_TOTAL_BYTES == 60 * 1024 * 1024


def test_collect_logs_reads_only_the_tail_of_a_large_file(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(logs, "MAX_FILE_BYTES", 100)
    marker = b"2026-12-18 11:00:00.0 tail-marker"
    payload = b"x" * 5000 + marker
    _write(tmp_path / "logs" / "agent_server.log", payload)
    _name, data = logs.collect_logs(tmp_path, now=NOW)[0]
    assert data.endswith(marker)
    assert len(data) == 100


def test_collect_logs_skips_files_with_only_old_records(tmp_path: Path) -> None:
    _write(tmp_path / "logs" / "agent_server.log", b"2026-12-01 10:00:00.0 nothing recent")
    assert logs.collect_logs(tmp_path, now=NOW) == []


def test_collect_logs_keeps_recent_worker_files_newest_first(tmp_path: Path, host_directories: Path) -> None:
    recent = (NOW - timedelta(hours=1)).timestamp()
    stale = (NOW - timedelta(hours=30)).timestamp()
    # The host writes Worker stderr next to the worker's other logs.
    directory = host_directories / "logs" / "worker"
    _write(directory / "runtime-worker-a.stderr.log", b"worker a", recent)
    _write(directory / "runtime-worker-b.stderr.log", b"worker b", recent - 60)
    _write(directory / "runtime-worker-old.stderr.log", b"worker old", stale)
    _write(directory / "unrelated.txt", b"ignored", recent)
    _write(directory / "runtime-worker-a.stdout.log", b"not stderr", recent)
    # The same file reached through the directory of the earlier layout is not sent twice.
    _write(host_directories / "logs" / "worker-logs" / "runtime-worker-a.stderr.log", b"worker a", recent)

    collected = logs.collect_logs(host_directories, now=NOW)
    assert collected == [("runtime-worker-a.stderr.log", b"worker a"), ("runtime-worker-b.stderr.log", b"worker b")]


def test_worker_logs_follow_the_directory_the_host_resolves(tmp_path: Path, host_directories: Path, monkeypatch) -> None:
    recent = (NOW - timedelta(hours=1)).timestamp()
    # The supervisor asks common.paths for the directory of Worker stderr; when the
    # host reports another one, the logs are read there and not from the default place.
    elsewhere = tmp_path / "elsewhere"
    monkeypatch.setattr(paths, "get_worker_output_logs_dir", lambda: elsewhere)
    _write(elsewhere / "runtime-worker-x.stderr.log", b"worker x", recent)
    _write(host_directories / "logs" / "worker" / "runtime-worker-a.stderr.log", b"worker a", recent)

    assert logs.collect_logs(host_directories, now=NOW) == [("runtime-worker-x.stderr.log", b"worker x")]


def test_worker_logs_of_the_earlier_layouts_are_still_found(tmp_path: Path, host_directories: Path) -> None:
    recent = (NOW - timedelta(hours=1)).timestamp()
    _write(host_directories / "run" / "worker-logs" / "runtime-worker-a.stderr.log", b"worker a", recent)
    _write(host_directories / "logs" / "worker-logs" / "runtime-worker-b.stderr.log", b"worker b", recent - 60)

    # Found in either directory; files of the same moment are listed newest first.
    assert [name for name, _data in logs.collect_logs(host_directories, now=NOW)] == [
        "runtime-worker-a.stderr.log", "runtime-worker-b.stderr.log",
    ]


def test_the_worker_log_directory_setting_is_honoured(tmp_path: Path, host_directories: Path, monkeypatch) -> None:
    recent = (NOW - timedelta(hours=1)).timestamp()
    # The setting is read by the host's own function, which the plugin asks for the directory.
    elsewhere = tmp_path / "elsewhere"
    monkeypatch.setenv(logs.WORKER_LOG_ENV, str(elsewhere))
    _write(elsewhere / "runtime-worker-x.stderr.log", b"worker x", recent)
    _write(host_directories / "logs" / "worker" / "runtime-worker-a.stderr.log", b"worker a", recent)

    assert logs.collect_logs(host_directories, now=NOW) == [("runtime-worker-x.stderr.log", b"worker x")]


def test_filter_session_lines_keeps_the_reported_conversation_and_the_unmarked_records() -> None:
    data = b"\n".join(
        [
            b'2026-12-18 11:00:00.000 | INFO | common | session_id=web_own | Executing tool: tool_search with args: {"query":"mine"}',
            b"Traceback continues the reported record: kept",
            b'2026-12-18 11:00:01.000 | INFO | common | session_id=web_other | Executing tool: tool_search with args: {"query":"someone else"}',
            b"Traceback continues the other record: dropped",
            b"2026-12-18 11:00:02.000 | INFO | server | request_returned session_id=None ok=True",
            b'2026-12-18 11:00:03.000 | INFO | gateway | {"session_id":"sess_other","message":"dropped"}',
            b"2026-12-18 11:00:04.000 | INFO | server | no conversation named: kept",
        ]
    )

    kept = logs.filter_session_lines(data, "web_own")
    assert b"mine" in kept and b"reported record: kept" in kept
    assert b"someone else" not in kept and b"other record: dropped" not in kept
    assert b"sess_other" not in kept
    assert b"session_id=None" in kept and b"no conversation named: kept" in kept

    # A record naming the reported conversation and another one is left out as well.
    mixed = b"2026-12-18 11:00:05.000 | INFO | server | session_id=web_own then session_id=web_other"
    assert mixed not in logs.filter_session_lines(mixed, "web_own")


def test_a_report_naming_no_conversation_carries_the_unmarked_records_only() -> None:
    data = b"\n".join(
        [
            b"2026-12-18 11:00:00.000 | INFO | server | request_returned session_id=None ok=True",
            b"2026-12-18 11:00:01.000 | INFO | server | startup complete",
            b'2026-12-18 11:00:02.000 | INFO | common | session_id=web_a | Executing tool: tool_search with args: {"query":"a"}',
            b'2026-12-18 11:00:03.000 | INFO | runner | session_id=web_b | {"event_type":"add_resource"}',
            b"Traceback of b: dropped",
        ]
    )

    kept = logs.filter_session_lines(data, None)
    assert kept == b"\n".join(
        [
            b"2026-12-18 11:00:00.000 | INFO | server | request_returned session_id=None ok=True",
            b"2026-12-18 11:00:01.000 | INFO | server | startup complete",
        ]
    )
    assert logs.filter_session_lines(data, "") == kept


def test_collect_logs_leaves_out_the_lines_of_other_conversations(tmp_path: Path, host_directories: Path) -> None:
    stamp = "2026-12-18 11:00:00.000"
    _write(
        host_directories / "logs" / "server" / "agent_server.log",
        f"{stamp} INFO | session_id=web_own | Executing tool: tool_search with args: {{\"query\":\"mine\"}}\n"
        f"{stamp} INFO | session_id=web_other | Executing tool: tool_search with args: {{\"query\":\"someone else\"}}\n"
        f"{stamp} INFO | request_returned session_id=None ok=True\n".encode(),
    )

    def lines(session_id: str | None) -> list[bytes]:
        return logs.collect_logs(host_directories, now=NOW, session_id=session_id)[0][1].splitlines()

    # The report of a failed turn carries its own conversation and the lines of no conversation.
    assert lines("web_own") == [
        f'{stamp} INFO | session_id=web_own | Executing tool: tool_search with args: {{"query":"mine"}}'.encode(),
        f"{stamp} INFO | request_returned session_id=None ok=True".encode(),
    ]
    # A report started from the sidebar names no conversation.
    assert lines(None) == [f"{stamp} INFO | request_returned session_id=None ok=True".encode()]


def test_a_line_cut_at_the_start_of_the_tail_is_not_read(tmp_path: Path) -> None:
    path = tmp_path / "agent_server.log"
    _write(path, b"2026-12-18 11:00:00.000 INFO first line is long\n2026-12-18 11:00:01.000 INFO second line\n")

    # The limit cuts into the first line; the rest of it names neither time nor conversation.
    assert logs.read_tail(path, 45) == b"2026-12-18 11:00:01.000 INFO second line\n"
    # A tail that is one cut line, with no line start in it, is returned as it is.
    assert logs.read_tail(path, 10) == b"cond line\n"


def test_collect_logs_never_reads_conversation_records_or_private_logs(tmp_path: Path, host_directories: Path) -> None:
    session = host_directories / "profile" / "agent" / "sessions" / "s1"
    _write(session / "history.jsonl", b"2026-12-18 11:00:00 private conversation")
    _write(session / "metadata.json", b"2026-12-18 11:00:00 private title")
    _write(host_directories / "logs" / "runtime" / "openjiuwen_runtime.log", b"2026-12-18 11:00:00 file contents")
    _write(tmp_path / "logs" / "runtime" / "openjiuwen_runtime.log", b"2026-12-18 11:00:00 file contents")
    _write(host_directories / "logs" / "channel" / "web" / "ws-dev.log", b"2026-12-18 11:00:00 web channel")
    # llm.log holds the request of a failed model call, in whichever layout it is written.
    for directory in (host_directories / "logs" / "worker", tmp_path / "logs", host_directories / "logs"):
        _write(
            directory / "llm.log",
            b'{"event_type":"llm_call_error","timestamp":"2026-12-18T11:00:00","messages":[{"role":"user","content":"private"}]}',
        )

    assert logs.collect_logs(host_directories, now=NOW) == []
    assert logs.collect_logs(tmp_path, now=NOW) == []
