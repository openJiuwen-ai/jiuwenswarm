"""Private JSONL rotation, including failures that must leave approval unaffected."""

import json
import os
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import get_context
from types import SimpleNamespace
from unittest.mock import Mock

import portalocker
import pytest

from jiuwenswarm.agents.harness.common.rails.permissions import _audit_files as storage
from jiuwenswarm.agents.harness.common.rails.permissions import persistent_audit as audit
from jiuwenswarm.agents.harness.common.rails.permissions.auto_reviewer import ReviewerRecommendation
from jiuwenswarm.common import utils
from tests.system_tests.test_readonly_observation_live import _LiveRun
from tests.unit_tests.agentserver.permissions.test_persistent_audit import _facts

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux audit privacy and locking contract")

_OWNER_READ_WRITE = stat.S_IRUSR | stat.S_IWUSR


def _write(writer, index=0):
    return writer.write(
        _facts(writer.data_root), decision="deny", reason=f"check_{index:03d}", degraded=False,
        extra={"record_kind": "permission_reviewer_assessment", "ignored": "NO_RAW_EXTRA",
               "reviewer_reason_code": {"x": "sk-synthetic-value-only"}},
        local_details=audit.LocalAuditDetails(
            f"inv_{index:03d}",
            ReviewerRecommendation("deny", "task_risk", "路径 /home/example/PRIVATE_ONLY.txt 凭据 sk-synthetic-value-only。"),
        ),
    )


def _slot(path, suffix):
    return path.with_name(f"{path.name}.{suffix}")


def test_importing_audit_does_not_initialize_the_workspace(tmp_path):
    script = """
import sys
from jiuwenswarm.common import _jsonl
assert "portalocker" not in sys.modules
from jiuwenswarm.agents.harness.common.rails.permissions import persistent_audit
assert "jiuwenswarm.common.utils" not in sys.modules
"""
    root = tmp_path / "data"
    root.mkdir(mode=0o700)
    env = {**os.environ, "JIUWENSWARM_HOME": str(tmp_path), "JIUWENSWARM_DATA_DIR": str(root)}
    subprocess.run([sys.executable, "-B", "-c", script], env=env, check=True, timeout=45)
    assert not (root / "permission_audit").exists()


def test_real_limit_and_exact_fit(tmp_path):
    assert storage._LOG_FILE_MAX_BYTES == 20 * 1024 * 1024
    path = audit.PersistentAuditWriter(data_root=tmp_path).audit_path
    line = b'{"n":1}\n'
    prefix, suffix = b'{"pad":"', b'"}\n'
    size = storage._LOG_FILE_MAX_BYTES - len(line)
    storage.append_audit_record(path, lambda fd: prefix + b"x" * (size - len(prefix + suffix)) + suffix)
    storage.append_audit_record(path, lambda fd: line)
    assert path.stat().st_size == storage._LOG_FILE_MAX_BYTES
    assert not _slot(path, 1).exists()
    original = path.stat()
    storage.append_audit_record(path, lambda fd: line)
    assert os.path.samestat(_slot(path, 1).stat(), original)
    assert path.read_bytes() == line


def test_one_byte_over_and_oversized_record(tmp_path, monkeypatch):
    path = audit.PersistentAuditWriter(data_root=tmp_path).audit_path
    line = b'{"text":"\\u8def"}\n'
    monkeypatch.setattr(storage, "_LOG_FILE_MAX_BYTES", len(line) * 2 - 1)
    for _ in range(2):
        storage.append_audit_record(path, lambda fd: line)
    with pytest.raises(ValueError, match="oversized_record"):
        storage.append_audit_record(path, lambda fd: line * 2)
    assert path.read_bytes() == _slot(path, 1).read_bytes() == line
    assert not _slot(path, 2).exists()


def test_private_retention_and_redaction_under_permissive_umask(tmp_path, monkeypatch, caplog):
    writer = audit.PersistentAuditWriter(data_root=tmp_path / "data")
    path = writer.audit_path
    old_mask = os.umask(0)
    try:
        assert _write(writer).persisted
        lock = _slot(path, "lock").stat()
        monkeypatch.setattr(storage, "_LOG_FILE_MAX_BYTES", path.stat().st_size + 16)
        for name in ("21", "1.old"):
            _slot(path, name).write_text("untouched")
        for index in range(1, 25):
            assert _write(writer, index).persisted
    finally:
        os.umask(old_mask)
    assert storage._LOG_FILE_BACKUP_COUNT == 20
    assert os.path.samestat(lock, _slot(path, "lock").stat())
    files = [_slot(path, i) for i in range(20, 0, -1)] + [path]
    assert set(path.parent.iterdir()) == set(files + [_slot(path, s) for s in ("lock", "21", "1.old")])
    for file in files + [_slot(path, "lock")]:
        info = file.stat()
        assert stat.S_IMODE(info.st_mode) == _OWNER_READ_WRITE
        assert info.st_uid == os.geteuid() and info.st_nlink == 1
        assert info.st_size <= storage._LOG_FILE_MAX_BYTES
    assert _slot(path, "21").read_text() == _slot(path, "1.old").read_text() == "untouched"
    rows = _LiveRun.audit(SimpleNamespace(root=writer.data_root))
    assert [r["invocation_id"] for r in rows] == [f"inv_{i:03d}" for i in range(4, 25)]
    for row in rows:
        assert row["model_recommendation"]["rationale"] == "路径 [path] 凭据 [redacted]。"
    for marker in ("PRIVATE_ONLY", "sk-synthetic", "NO_RAW_EXTRA"):
        assert marker not in str(rows) + caplog.text


@pytest.fixture
def full(tmp_path, monkeypatch):
    writer = audit.PersistentAuditWriter(data_root=tmp_path)
    assert _write(writer).persisted
    monkeypatch.setattr(storage, "_LOG_FILE_MAX_BYTES", writer.audit_path.stat().st_size + 16)
    return writer


@pytest.mark.parametrize("private", [True, False])
def test_directory_alias_with_parent_segment_rotates_only_locked_files(tmp_path, monkeypatch, private):
    child = tmp_path / "physical" / "child"
    child.mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(child, target_is_directory=True)
    root = alias / ".." / "data"
    writer = audit.PersistentAuditWriter(data_root=root)
    relative = writer.audit_path.relative_to(root)
    other = tmp_path / "data" / relative
    other.parent.mkdir(parents=True)
    protected = {other: b"unrelated", _slot(other, 1): b"history", _slot(other, 20): b"oldest"}
    for path, content in protected.items():
        path.write_bytes(content)
    actual = child.parent / "data" / relative
    if private:
        assert _write(writer).persisted
        monkeypatch.setattr(storage, "_LOG_FILE_MAX_BYTES", actual.stat().st_size + 16)
        assert _write(writer, 1).persisted
    else:
        for i in range(2):
            utils.append_jsonl_log(writer.audit_path, {"reason": f"check_{i:03d}"}, max_bytes=25)
    assert json.loads(_slot(actual, 1).read_bytes())["reason"] == "check_000"
    assert json.loads(actual.read_bytes())["reason"] == "check_001"
    assert {path: path.read_bytes() for path in other.parent.iterdir()} == protected


def test_rebuild_private_fields_for_final_descriptor(full, monkeypatch):
    path = full.audit_path
    original = path.stat()
    monkeypatch.setattr(audit, "_is_private_audit_file", lambda fd: os.path.samestat(os.fstat(fd), original))
    assert _write(full, 1).persisted
    assert "model_recommendation" in json.loads(_slot(path, 1).read_bytes())
    assert {"model_recommendation", "invocation_id"}.isdisjoint(json.loads(path.read_bytes()))


@pytest.mark.parametrize("slot", ["lock", 1, 20])
@pytest.mark.parametrize("kind", ["symlink", "dangling", "hardlink", "fifo", "shared", "directory"])
def test_unsafe_slots_stop_before_moving_any_file(full, slot, kind):
    path = full.audit_path
    old = path.read_bytes()
    first = _slot(path, 2)
    first.write_bytes(b"{}\n")
    first.chmod(_OWNER_READ_WRITE)
    suspect = _slot(path, slot)
    if slot == "lock":
        suspect.unlink()
    target = full.data_root / "protected"
    target.write_bytes(b"untouched")
    target.chmod(_OWNER_READ_WRITE)
    if kind == "symlink":
        suspect.symlink_to(target)
    elif kind == "dangling":
        suspect.symlink_to(full.data_root / "missing")
    elif kind == "hardlink":
        suspect.hardlink_to(target)
    elif kind == "fifo":
        os.mkfifo(suspect)
    elif kind == "directory":
        suspect.mkdir()
    else:
        suspect.touch(mode=0o644)
        suspect.chmod(0o644)
    before = suspect.lstat()
    assert _write(full, 1).degraded
    assert os.path.samestat(before, suspect.lstat())
    assert path.read_bytes() == old and target.read_bytes() == b"untouched"
    assert not (full.data_root / "missing").exists()
    assert first.read_bytes() == b"{}\n"


@pytest.mark.parametrize("unsafe", ["root_link", "dir_link", "root_writable", "dir_writable", "hardlink",
                                    "shared", "oversized", "partial"])
def test_do_not_repair_or_rotate_untrusted_or_incomplete_files(full, unsafe):
    path = full.audit_path
    if unsafe in ("root_link", "dir_link"):
        directory = full.data_root if unsafe == "root_link" else path.parent
        # Keep all fixtures under the isolated temporary directory.
        if unsafe == "root_link":
            link = directory / "alias"
            link.symlink_to(directory, target_is_directory=True)
            full = audit.PersistentAuditWriter(data_root=link)
        else:
            destination = directory.rename(directory.with_name("original"))
            directory.symlink_to(destination, target_is_directory=True)
    elif unsafe.endswith("_writable"):
        (path.parent if unsafe == "dir_writable" else full.data_root).chmod(0o777)
    elif unsafe == "hardlink":
        (full.data_root / "other").hardlink_to(path)
    elif unsafe == "shared":
        path.chmod(0o644)
    elif unsafe == "oversized":
        path.write_bytes(b"x" * storage._LOG_FILE_MAX_BYTES + b"\n")
    else:
        path.write_bytes(b'{"incomplete"')
    old = path.read_bytes()
    assert _write(full, 1).degraded
    assert path.read_bytes() == old and not _slot(path, 1).exists()


@pytest.mark.parametrize("failure", ["rename", "reopen", "write", "flush"])
def test_faults_warn_once_then_recover_without_leaking(full, monkeypatch, failure):
    path = full.audit_path
    old = path.read_bytes()
    warn = Mock()
    monkeypatch.setattr(audit.logger, "warning", warn)

    def fail(*args, **kwargs):
        raise OSError("PRIVATE_ERROR")

    def faulty_open(target, mode, **kwargs):
        if mode == "x+b" and failure == "reopen":
            fail()
        stream = open(target, mode, **kwargs)
        if failure == "write" or (mode == "x+b" and failure == "flush"):
            setattr(stream, failure, fail)
        return stream

    with monkeypatch.context() as patch:
        if failure == "rename":
            patch.setattr(storage, "_rotate_jsonl", fail)
        else:
            patch.setattr(storage, "open", faulty_open, raising=False)
        assert _write(full, 1).degraded
        if failure in ("rename", "write"):
            assert _write(full, 2).degraded
        assert warn.call_count == 1
        assert "PRIVATE" not in str(warn.call_args) and "inv_" not in str(warn.call_args)
        assert (path if failure == "rename" else _slot(path, 1)).read_bytes() == old
    assert _write(full, 3).persisted
    assert warn.call_count == 2 and "recovered" in str(warn.call_args)


def test_alerts_are_limited_per_category_and_reset_after_recovery(full, monkeypatch):
    clock = Mock(return_value=0)
    monkeypatch.setattr(audit, "time", SimpleNamespace(time=time.time, monotonic=clock))
    warn = Mock()
    monkeypatch.setattr(audit.logger, "warning", warn)
    with monkeypatch.context() as patch:
        append = Mock(side_effect=[TimeoutError(), TimeoutError(), PermissionError(), TimeoutError()])
        patch.setattr(audit, "append_audit_record", append)
        assert _write(full).degraded
        clock.return_value = 59
        assert _write(full).degraded and warn.call_count == 1
        assert _write(full).degraded and warn.call_count == 2
        clock.return_value = 60
        assert _write(full).degraded and warn.call_count == 3
    assert _write(full).persisted and _write(full).persisted
    assert warn.call_count == 4
    monkeypatch.setattr(audit, "append_audit_record", Mock(side_effect=TimeoutError()))
    assert _write(full).degraded and warn.call_count == 5


@pytest.mark.parametrize("strategy", ["thread", "file"])
def test_bounded_wait_and_independent_diagnostics_lock(full, monkeypatch, strategy):
    monkeypatch.setattr(storage, "_LOCK_TIMEOUT", 0.05)
    lock = storage._AUDIT_LOCK if strategy == "thread" else portalocker.Lock(_slot(full.audit_path, "lock"))
    with lock:
        start = time.monotonic()
        assert _write(full, 1).degraded
        assert time.monotonic() - start < 1
    with utils._JSONL_LOG_LOCK:
        assert _write(full, 2).persisted


def _write_concurrently(root, number, barrier):
    storage._LOG_FILE_MAX_BYTES = 4096
    writers = [audit.PersistentAuditWriter(data_root=root) for _ in range(2)]
    barrier.wait(timeout=45)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = pool.map(lambda i: _write(writers[i % 2], i), range(number * 20, number * 20 + 20))
        assert all(row.persisted for row in results)


def test_concurrent_writers_round_trip_every_record(tmp_path):
    context = get_context("spawn")
    barrier = context.Barrier(2)
    processes = [context.Process(target=_write_concurrently, args=(tmp_path, n, barrier)) for n in range(2)]
    for process in processes:
        process.start()
    try:
        for process in processes:
            process.join(60)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.kill()
            process.join()
    path = audit.PersistentAuditWriter(data_root=tmp_path).audit_path
    assert _slot(path, 1).exists()
    rows = _LiveRun.audit(SimpleNamespace(root=tmp_path))
    assert sorted(r["invocation_id"] for r in rows) == [f"inv_{i:03d}" for i in range(40)]
