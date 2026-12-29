# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the one-command CPU capture with no elevated subprocesses."""

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.unit_tests.test_jw_diagnose import CLI, PRIVATE, ROOT, SCRIPTS, data, invoke


@pytest.fixture(autouse=True)
def scripts_path(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))


@pytest.fixture
def worker(data: Path):
    modules = data / "fixture"
    module = modules / "jiuwenswarm/server/worker"
    module.mkdir(parents=True)
    for folder in (module, module.parent, module.parent.parent):
        (folder / "__init__.py").touch()
    (module / "main.py").write_text("import sys\nsys.stdin.readline()\n")
    command = [
        sys.executable, "-B", "-m", "jiuwenswarm.server.worker.main",
        "--socket", str(data / "run/runtime-fixture.sock"),
    ]
    with subprocess.Popen(command, cwd=modules, env=dict(os.environ, PYTHONPATH=str(modules)),
                          stdin=subprocess.PIPE) as child:
        try:
            yield child
        finally:
            child.stdin.close()
            child.wait(timeout=10)


@pytest.fixture
def simulated_sudo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if os.name != "posix" or os.geteuid() == 0:
        pytest.skip("The manual handoff requires a regular POSIX user")
    directory = tmp_path / "user's tools"
    directory.mkdir()
    spy = directory / "py-spy"
    spy.write_text(
        "#!/bin/sh\n"
        "if [ \"$TEST_TICKET\" != 1 ]; then echo 'Permission denied' >&2; exit 1; fi\n"
        "while [ \"$#\" -gt 1 ] && [ \"$1\" != --output ]; do shift; done\n"
        "[ \"$1\" = --output ] && [ -f \"$2\" ] || exit 4\n"
        f"printf '%s\\n' 'run (/{PRIVATE}/main.py:4);work (hot.py:5) 9' 'run (main.py:4) 1' > \"$2\"\n"
        "exit \"$TEST_STATUS\"\n",
    )
    spy.chmod(0o700)
    ticket = directory / "simulate"
    ticket.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = -v ]; then exit 0; fi\n"
        "[ \"$1\" = -n ] && [ \"$2\" = -- ] || exit 3\n"
        "shift 2\n"
        "TEST_TICKET=1 exec \"$@\"\n",
    )
    ticket.chmod(0o700)
    monkeypatch.delenv("TEST_TICKET", raising=False)
    monkeypatch.setenv("PATH", str(directory) + os.pathsep + os.environ["PATH"])
    return ticket


def simulate(command: str, ticket: Path, status: int = 0) -> subprocess.CompletedProcess:
    assert command.count("/usr/bin/sudo") == 2
    script = command.replace("/usr/bin/sudo", shlex.quote(str(ticket)))
    assert "/usr/bin/sudo" not in script
    return subprocess.run(
        ["/bin/zsh" if sys.platform == "darwin" else "/bin/sh", "-c", script],
        env=dict(os.environ, TEST_STATUS=str(status)), cwd=ticket.parent,
        capture_output=True, text=True, timeout=20,
    )


def test_user_command_and_automatic_readback(data: Path, simulated_sudo: Path, worker: subprocess.Popen):
    output = data / "collector's $HOME"
    selected = next(row for row in invoke(data, "discover")["processes"] if row["pid"] == worker.pid)
    common = ["profile", "--output-root", str(output)]
    request = invoke(data, *common, "--identity", selected["identity"], "--duration", "2", "--gil", "--lang", "zh")
    assert request["attach"] == "manual_required" and "终端" in request["message"]
    command = request["command"]
    assert f"record --pid {worker.pid} --duration 2 --rate 50 --format raw --gil" in command
    assert str(simulated_sudo.with_name("py-spy").resolve()) in shlex.split(command)
    job = output / request["profile_id"]
    assert job.stat().st_mode & 0o777 == 0o700
    assert {f.name for f in job.iterdir()} == {"request.json"}
    resume = [*common, "--resume", job.name, "--lang", "en"]
    assert invoke(data, *resume)["attach"] == "pending"
    reader = [sys.executable, "-B", str(CLI), "--format", "json", *resume, "--wait", "12"]
    with subprocess.Popen(reader, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as observer:
        result = simulate(command, simulated_sudo)
        assert result.returncode == 0, result.stderr
        stdout, stderr = observer.communicate(timeout=20)
        assert observer.returncode == 0, stderr
    report = json.loads(stdout)
    assert report["attach"] == "verified" and report["identity"] == selected["identity"]
    assert report["gil_only"] and report["report_lang"] == "zh"
    assert report["resources"]["cpu_pct_one_core"] >= 0
    assert min(report["resources"]["rss"]) > 0 and min(report["resources"]["threads"]) >= 1
    assert report["worker_progress"]["received"] == 0
    assert report["hotspot"] == {"frame": "hot.py:5:work", "samples": 9, "share_pct": 90.0}
    assert report["inclusive"][0] == ["main.py:4:run", 10]
    assert report["hot_path"] == {"frames": ["main.py:4:run", "hot.py:5:work"], "samples": 9}
    assert "Python frame" in report["message"]
    assert "栈帧" in json.loads((job / "profile.json").read_text())["message"]
    assert (job / "stacks.raw").stat().st_mode & 0o777 == 0o600
    assert not (job / "stacks.part").exists()
    assert Path(report["svg"]) == job / "flame.svg"
    assert "hot.py:5:work" in (job / "flame.svg").read_text()
    assert "火焰图" in Path(report["report"]).read_text() and "90.0%" in result.stdout
    assert PRIVATE not in stdout + result.stdout + result.stderr
    for name in ("profile.json", "profile.md", "flame.svg"):
        assert PRIVATE not in (job / name).read_text()
    worker.stdin.close()
    worker.wait(timeout=10)
    assert "Flame graph" in invoke(data, *resume, text=True)
    assert "调用栈样本数" in invoke(data, *common, "--resume", job.name, "--lang", "zh", text=True)


def test_failed_or_stale_command_cannot_publish(data: Path, simulated_sudo: Path, worker: subprocess.Popen):
    identity = next(row["identity"] for row in invoke(data, "discover")["processes"] if row["pid"] == worker.pid)
    args = ["profile", "--identity", identity, "--duration", "1", "--lang", "en"]
    request = invoke(data, *args)
    job = Path(request["svg"]).parent
    assert simulate(request["command"], simulated_sudo, status=1).returncode != 0
    assert (job / "stacks.part").read_bytes()
    assert invoke(data, "profile", "--resume", job.name)["attach"] == "manual_failed"
    assert not (job / "profile.json").exists() and not (job / "flame.svg").exists()
    cancelled = invoke(data, *args)
    assert simulate(cancelled["command"], Path("/usr/bin/false")).returncode != 0
    assert invoke(data, "profile", "--resume", cancelled["profile_id"])["attach"] == "manual_failed"
    assert not (Path(cancelled["svg"]).parent / "started.json").exists()
    retry = invoke(data, *args)
    worker.stdin.close()
    worker.wait(timeout=10)
    assert simulate(retry["command"], simulated_sudo).returncode != 0
    assert not (Path(retry["svg"]).parent / "stacks.part").exists()
    assert "失败" in invoke(data, "profile", "--resume", retry["profile_id"], "--lang", "zh", text=True)


def test_only_permission_denial_offers_manual_capture(monkeypatch: pytest.MonkeyPatch):
    from jwdiag import profiles

    monkeypatch.setattr(profiles, "discover", lambda: [{"identity": "12@42", "role": "worker", "pid": 12}])
    monkeypatch.setattr(profiles.platform, "system", lambda: "Linux")
    monkeypatch.setattr(profiles.shutil, "which", lambda name: "/tool/py-spy")
    messages = iter([b"cannot find Python", b"Permission Denied: try running again with elevated permissions"])

    def run(args: list[str], stdin: int, stdout: int, stderr: int, timeout: int) -> subprocess.CompletedProcess:
        assert args[:4] == ["/tool/py-spy", "record", "--pid", "12"]
        return subprocess.CompletedProcess(args, 1, stderr=next(messages))

    monkeypatch.setattr(profiles.subprocess, "run", run)
    assert profiles.attach("12@42", 2, False, None)["attach"] == "failed"
    expected = "permission_required" if os.name == "posix" and os.geteuid() != 0 else "failed"
    assert profiles.attach("12@42", 2, False, None)["attach"] == expected
    with pytest.raises(ValueError):
        profiles.attach("12@42", 61, False, None)


def test_resume_rejects_invalid_id_and_wait(data: Path):
    from jwdiag import handoff

    for name, wait in (("../outside", 0), ("cpu-" + "a" * 32, -1), ("cpu-" + "a" * 32, 601)):
        with pytest.raises(ValueError):
            handoff.resume(data, name, wait)


def test_direct_profile_publishes_without_manual_request(data: Path, monkeypatch: pytest.MonkeyPatch):
    from jwdiag import handoff, profiles

    row = {"identity": "42@100", "pid": 42, "role": "worker"}
    monkeypatch.setattr(profiles, "discover", lambda: [row])
    monkeypatch.setattr(profiles.platform, "system", lambda: "Linux")
    monkeypatch.setattr(profiles.shutil, "which", lambda name: "/tool/py-spy")

    def record(args: list[str], stdin: int, stdout: int, stderr: int, timeout: int) -> subprocess.CompletedProcess:
        assert args[0] == "/tool/py-spy" and "--gil" not in args
        Path(args[-1]).write_text("run (main.py:2);read (io.py:5) 8\n")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(profiles.subprocess, "run", record)
    report = handoff.capture(data, row["identity"], 5, False, None, "en")
    assert report["attach"] == "verified" and "command" not in report
    assert "Most frequent call path" in Path(report["report"]).read_text()
    assert Path(report["svg"]).is_file() and report["rate_hz"] == 50
    assert not (data / report["profile_id"] / "request.json").exists()
    assert handoff.resume(data, report["profile_id"], 0)["stack_samples"] == 8


def test_profile_rejects_partial_replaced_or_expired_data(
    data: Path, simulated_sudo: Path, monkeypatch: pytest.MonkeyPatch,
):
    from jwdiag import handoff, profiles

    row = {"identity": "42@100", "pid": 42, "role": "worker"}
    monkeypatch.setattr(profiles, "discover", lambda: [row])
    monkeypatch.setattr(profiles.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(handoff.paths, "get_user_workspace_dir", lambda: data)
    graph = data / "user specified.svg"
    request = handoff.capture(data, row["identity"], 5, False, graph, "en")
    job = data / request["profile_id"]
    assert shlex.quote(str(graph)) in request["command"]
    handoff.begin(job)
    with pytest.raises(ValueError):
        handoff.begin(job)
    partial = job / "stacks.part"
    partial.write_text("read (io.py:4) 12\n")
    assert handoff.resume(data, job.name, 0.01)["attach"] == "pending"
    row["identity"] = "42@101"
    with pytest.raises(ValueError):
        handoff.finish(job, graph, "en")
    row["identity"] = "42@100"
    partial.rename(job / "original")
    partial.write_text("different (bad.py:1) 50\n")
    with pytest.raises(ValueError):
        handoff.finish(job, graph, "en")
    assert not (job / "profile.json").exists() and not graph.exists()
    retry = handoff.capture(data, row["identity"], 5, False, graph, "en")
    expired = data / retry["profile_id"]
    request_file = expired / "request.json"
    payload = json.loads(request_file.read_text())
    payload["created"] = time.time() - 901
    request_file.write_text(json.dumps(payload))
    assert handoff.resume(data, expired.name, 1)["attach"] == "expired"
    with pytest.raises(ValueError):
        handoff.begin(expired)
    assert not (expired / "started.json").exists()


def test_window_correlates_only_matching_worker_file_generation_and_pid(data: Path, monkeypatch: pytest.MonkeyPatch):
    from jwdiag import evidence
    from jwdiag.profile_window import resources, worker_progress

    monkeypatch.setattr(evidence, "log_sources", lambda: {"worker": data})
    monkeypatch.setattr(evidence, "log_files", lambda: [("worker", f, f.stat()) for f in data.glob("*.log")])
    first = {"timestamp": 100, "message": "[Worker] request_received", "pid": 42, "generation": 4,
             "request_id": "r1", "dispatch_id": "d1", "content": PRIVATE}
    last = {"timestamp": 100.25, "message": "[Worker] request_finished", "ok": True,
            "delivered_to_gateway": True, "request_id": "r1", "dispatch_id": "d1", "generation": 4}
    rows = [
        first, last, dict(first, dispatch_id="wrong", pid=40), dict(last, dispatch_id="wrong"),
        dict(first, dispatch_id="epoch"), dict(last, dispatch_id="epoch", generation=5),
        dict(first, dispatch_id="other_file"), dict(first, dispatch_id="partial"),
        dict(last, dispatch_id="partial", timestamp=300),
    ]
    (data / "worker.log").write_text("".join(json.dumps(row) + "\n" for row in rows))
    (data / "unrelated.log").write_text(json.dumps(dict(last, dispatch_id="other_file")) + "\n")
    result = worker_progress(42, 99, 102)
    assert result["received"] == 4 and result["finished"] == result["ok"] == result["delivered"] == 1
    assert result["median_ms"] == 250 and result["slowest"]["refs"][0] == "worker/worker.log@0"
    assert PRIVATE not in json.dumps(result)
    start = {"monotonic": 100, "cpu_seconds": 1, "identity": "42@1", "rss": 2000, "threads": 1}
    end = dict(start, monotonic=102, cpu_seconds=1.25)
    assert resources(start, end)["cpu_pct_one_core"] == 12.5
    assert resources(start, dict(end, identity="42@2")) == {}


def test_worker_recommendation_separates_legacy_missing_and_shared_endpoints(
    data: Path, monkeypatch: pytest.MonkeyPatch,
):
    from jwdiag import host

    monkeypatch.delenv("JIUWENSWARM_RUNTIME_SOCKET", raising=False)
    monkeypatch.setattr(host, "deployment_scope", lambda: "a" * 64)
    legacy = host.worker_endpoint(["--socket", str(data / "runtime-worker.sock")])
    current = host.worker_endpoint(["--socket", str(data / ("runtime-" + "a" * 16 + ".sock"))])
    assert current["scope"] == "current" and legacy["scope"] == "legacy"
    if os.name == "posix":
        assert current["state"] == "missing"
    rows = [{"role": "worker", "identity": "1@a", "endpoint": legacy},
            {"role": "worker", "identity": "2@b", "endpoint": current}]
    assert host.preferred_worker(rows) is None
    current.update(state="socket", agentserver_parent=True)
    assert host.preferred_worker(rows) == "2@b"
    rows.append(dict(rows[-1], identity="3@c"))
    assert host.preferred_worker(rows) is None


def test_denied_socket_inspection_keeps_other_process_measurements(monkeypatch: pytest.MonkeyPatch):
    import psutil
    from jwdiag import host

    def denied(process: psutil.Process):
        raise psutil.AccessDenied(process.pid)

    monkeypatch.setattr(psutil.Process, "net_connections", denied)
    process = psutil.Process()
    sampled = host.process_sample({"pid": process.pid, "birth": process.create_time()}, True)
    assert sampled["rss"] > 0
    assert "connections" not in sampled and "local_links" not in sampled
