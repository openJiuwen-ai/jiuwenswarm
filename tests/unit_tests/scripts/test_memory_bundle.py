# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regression coverage for the frozen Memory verification gate."""

import os
import subprocess
import sys
from email.message import Message
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import memory_bundle, verify_memory_bundle as verifier


@pytest.mark.asyncio
@pytest.mark.parametrize("check_portal", [False, True], ids=["sdk", "portal"])
async def test_real_memory_bundle_verifier(tmp_path, monkeypatch, caplog, check_portal):
    from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import AgentMemoryMemoryProvider

    for key in list(verifier.os.environ):
        if key.startswith(("JIUWEN_MEMORY_", "EMBED_")):
            monkeypatch.delenv(key)
    await verifier.verify_memory_runtime(tmp_path, check_portal=check_portal)
    skipped = "bundled JiuwenMemory SDK lacks Portal support" in caplog.text
    assert skipped == (check_portal and not hasattr(AgentMemoryMemoryProvider, "open_portal"))


@pytest.mark.parametrize(("homepage", "bootstrap", "error"), [
    (b"<html></html>", b'{"session_token":"test-session"}', None),
    (b"", b"", "did not serve its entry page"),
    (b"<html></html>", b"<html></html>", "invalid bootstrap response"),
    (b"<html></html>", b"{}", "did not accept its launch token"),
])
def test_portal_http_check(monkeypatch, homepage, bootstrap, error):
    def open_portal(request, *, timeout):
        assert timeout == 10
        response = BytesIO(homepage if isinstance(request, str) else bootstrap)
        response.status = 200
        response.headers = Message()
        if isinstance(request, str):
            assert request == "http://127.0.0.1:8137/portal/?language=zh"
            response.headers["Content-Type"] = "text/html"
        else:
            assert request.full_url == "http://127.0.0.1:8137/portal/api/bootstrap"
            assert request.get_method() == "POST"
            assert request.get_header("Origin") == "http://127.0.0.1:8137"
            assert request.data == b'{"token": "test-access", "embedded": true}'
        return response

    monkeypatch.setattr(verifier, "build_opener", lambda *_: SimpleNamespace(open=open_portal))
    url = "http://127.0.0.1:8137/portal/?language=zh#access=test-access"
    if error is None:
        verifier.verify_memory_portal(url)
    else:
        with pytest.raises(RuntimeError, match=error):
            verifier.verify_memory_portal(url)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["initialize", "text_tools", "video_tools", "portal"])
async def test_verifier_rejects_sdk_failures_and_closes_provider(monkeypatch, tmp_path, failure):
    instances = []

    class Provider:
        def __init__(self, config_dict, **kwargs):
            self.video = "local_media_roots" in config_dict["globals"]
            self.is_initialized = False
            self.closed = False
            instances.append(self)

        async def initialize(self, **kwargs):
            self.is_initialized = failure != "initialize"

        def get_tool_schemas(self):
            names = {"agent_memory_search", "agent_memory_conclude", "agent_memory_read_md_file"}
            if failure == "text_tools":
                names.remove("agent_memory_search")
            if self.video and failure != "video_tools":
                names.update({"agent_memory_video_submit", "agent_memory_video_status"})
            return [{"name": name} for name in names]

        async def shutdown(self):
            self.closed = True

        async def open_portal(self):
            return None

    monkeypatch.setitem(sys.modules, "jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider", SimpleNamespace(
        AgentMemoryMemoryProvider=Provider,
    ))
    monkeypatch.setitem(sys.modules, "jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder", SimpleNamespace(
        _build_security_provider=lambda org, user: object(),
    ))
    with pytest.raises(RuntimeError):
        await verifier.verify_memory_runtime(tmp_path, check_portal=failure == "portal")
    assert instances and all(provider.closed for provider in instances)


@pytest.mark.parametrize("http_only", [False, True])
def test_launcher_isolates_config_and_model_environment(monkeypatch, tmp_path, http_only):
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "real-user"))
    monkeypatch.setenv("JIUWEN_MEMORY_LOCAL_MEDIA_ROOTS", '[{"root":"private"}]')
    monkeypatch.setenv("EMBED_API_KEY", "private")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_WORKSPACE_READY", "1")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "source-checkout"))
    calls = []

    def run(command, cwd, env, **kwargs):
        assert cwd != tmp_path / "real-user"
        assert env["JIUWENSWARM_DATA_DIR"] == str(cwd)
        assert env["HOME"] == env["USERPROFILE"] == str(cwd)
        assert Path(env["APPDATA"]).is_relative_to(cwd)
        assert Path(env["LOCALAPPDATA"]).is_relative_to(cwd)
        assert "JIUWEN_MEMORY_LOCAL_MEDIA_ROOTS" not in env
        assert "EMBED_API_KEY" not in env
        assert "JIUWENSWARM_RUNTIME_WORKSPACE_READY" not in env
        assert "PYTHONPATH" not in env
        assert command[2:] == (["--http-only"] if http_only else [])
        assert (cwd / "config").is_dir()
        calls.append(cwd)
        return SimpleNamespace(returncode=7)

    monkeypatch.setattr(verifier.subprocess, "run", run)
    assert verifier.run_isolated(tmp_path / "backend.exe", http_only=http_only) == 7
    assert len(calls) == 1 and not calls[0].exists()


def test_collection_scope_covers_security_and_excludes_optional_model_backends():
    packages = memory_bundle.MEMORY_RUNTIME_PACKAGES
    modules = memory_bundle.MEMORY_RUNTIME_MODULES
    assert "jiuwen_memory.common.security" in packages
    assert "jiuwen_memory_entry.local" not in packages
    assert "jiuwen_memory_adapter.continuity" in packages
    assert "jiuwen_memory.common.trace.trace_impl" in packages
    assert "jiuwen_memory.common.normalizer.normalizer_impl" in packages
    assert "jiuwen_memory.storage.shadow_impl.sqlite_shadow_index" in modules
    assert "jiuwen_memory.storage.watchdog_impl.local_watchdog" in modules
    assert "jiuwen_memory.storage.fs_impl.encrypted_fs_store" in modules
    assert "jiuwen_memory.storage.kv_impl.encrypted_kv_store" in modules
    assert "jiuwen_memory" not in packages
    assert not any("bge" in name or "spacy" in name or "milvus" in name for name in modules)


@pytest.mark.parametrize("local_mode", ["http-only", "local", "missing-template"])
def test_spec_collects_memory_resources(tmp_path, local_mode):
    hooks = pytest.importorskip("PyInstaller.utils.hooks", reason="Requires the dev packaging extra")
    spec = Path(__file__).resolve().parents[3] / "scripts" / "jiuwenswarm.spec"
    source = spec.read_text(encoding="utf-8")
    start = source.index("memory_prompt_datas = collect_data_files(")
    end = source.index("# Gateway reads the product version", start)
    packages = []
    local_package = "jiuwen_memory_entry.local"
    template = tmp_path / "service_template.yaml"
    template.write_text("memory: {}\n", encoding="utf-8")

    def collect(package, **kwargs):
        packages.append(package)
        if package == local_package:
            assert kwargs["includes"] == ["service_template.yaml"]
            if local_mode == "missing-template":
                return []
            return [(str(template), "jiuwen_memory_entry/local")]
        return hooks.collect_data_files(package, **kwargs)

    def find_spec(package):
        assert package == local_package
        return None if local_mode == "http-only" else object()

    namespace = {
        "datas": [],
        "collect_data_files": collect,
        "importlib": SimpleNamespace(util=SimpleNamespace(find_spec=find_spec)),
    }
    if local_mode == "missing-template":
        with pytest.raises(SystemExit, match="service_template.yaml"):
            exec(compile(source[start:end], str(spec), "exec"), namespace)
        return
    exec(compile(source[start:end], str(spec), "exec"), namespace)

    expected = {
        "jiuwen_memory.construction", "jiuwen_memory_entry.portal",
        "jiuwen_memory_adapter.continuity", "jiuwen_memory_entry.core",
    }
    if local_mode == "local":
        expected.add(local_package)
        assert (str(template), "jiuwen_memory_entry/local") in namespace["datas"]
    assert set(packages) == expected
    paths = [Path(path) for path, _ in namespace["datas"]]
    assert paths and all(path.is_file() for path in paths)
    assert {"index.html", "config_loader.py"} <= {path.name for path in paths}


def test_local_bundle_verifier_creates_config_without_starting_a_service(tmp_path, monkeypatch):
    pytest.importorskip("jiuwen_memory_entry.local", reason="Local code retained; unavailable in JiuwenMemory 0.2.2")
    from jiuwen_memory_entry.local import mcp_check, swarm

    def unexpected_start(*_args, **_kwargs):
        raise AssertionError("Bundle verification must not start a Local service")

    monkeypatch.setattr(swarm.SwarmLocalService, "start", unexpected_start)
    monkeypatch.setattr(mcp_check, "check_bridge", unexpected_start)
    monkeypatch.setattr(swarm.SwarmLocalService, "close", unexpected_start)
    verifier.verify_local_memory_bundle(tmp_path)
    assert (tmp_path / "local" / "service.yaml").is_file()
    assert not (tmp_path / "local" / "run" / "service.json").exists()
    assert not list((tmp_path / "local" / "installs").iterdir())


def test_local_bundle_verifier_rejects_missing_mcp_bridge(monkeypatch, tmp_path):
    pytest.importorskip("jiuwen_memory_entry.local", reason="Local code retained; unavailable in JiuwenMemory 0.2.2")
    original = verifier.import_module

    def without_bridge(name):
        if name == "jiuwen_memory_adapter.continuity.mcp":
            raise ModuleNotFoundError(f"No module named '{name}'")
        return original(name)

    monkeypatch.setattr(verifier, "import_module", without_bridge)
    with pytest.raises(ModuleNotFoundError, match="continuity.mcp"):
        verifier.verify_local_memory_bundle(tmp_path)
    assert not (tmp_path / "local").exists()


def test_real_local_memory_bridge_bundle_verifier(tmp_path):
    pytest.importorskip("jiuwen_memory_entry.local", reason="Local code retained; unavailable in JiuwenMemory 0.2.2")
    from jiuwen_memory_entry.local.discovery import live_discovery
    from jiuwen_memory_entry.local.home import MemoryHome

    verifier.verify_local_memory_bundle(tmp_path, check_mcp=True)
    assert live_discovery(MemoryHome(tmp_path / "local")) is None


@pytest.mark.parametrize("failure", [None, "service", "bridge"])
@pytest.mark.parametrize("stop_failure", [None, "return", "raise"])
def test_explicit_local_mcp_probe_always_stops_its_isolated_service(
    tmp_path, monkeypatch, caplog, failure, stop_failure,
):
    pytest.importorskip("jiuwen_memory_entry.local", reason="Local code retained; unavailable in JiuwenMemory 0.2.2")
    from jiuwen_memory_entry.local import mcp_check, swarm

    calls = []
    expected_home = tmp_path / "local"
    original_error = ValueError(f"{failure} failed")
    stop_error = OSError("stop raised")

    def start(owner):
        assert owner.home.root == expected_home
        calls.append("start")
        if failure == "service":
            raise original_error

    def bridge(install, directory):
        assert Path(install.memory_home) == expected_home
        assert directory == expected_home / "run"
        assert (expected_home / "installs" / install.install_id / "token").is_file()
        calls.append("bridge")
        if failure == "bridge":
            raise original_error

    def stop(owner):
        assert owner.home.root == expected_home
        calls.append("stop")
        if stop_failure == "raise":
            raise stop_error
        if stop_failure == "return":
            return {"state": "killed"}
        return {"state": "closed"}

    def probe():
        # An unrelated caller exception must not hide a cleanup-only failure.
        try:
            raise LookupError("caller is handling another error")
        except LookupError:
            verifier.verify_local_memory_bundle(tmp_path, check_mcp=True)

    monkeypatch.setattr(swarm.SwarmLocalService, "start", start)
    monkeypatch.setattr(mcp_check, "check_bridge", bridge)
    monkeypatch.setattr(swarm.SwarmLocalService, "close", stop)
    if failure:
        with pytest.raises(ValueError, match=f"{failure} failed") as caught:
            probe()
        assert caught.value is original_error
        if stop_failure:
            assert "Isolated JiuwenMemory service cleanup failed" in caplog.text
            assert "cleanup failed" in "\n".join(original_error.__notes__)
    elif stop_failure == "return":
        with pytest.raises(RuntimeError, match="cleanup was not confirmed"):
            probe()
    elif stop_failure == "raise":
        with pytest.raises(OSError, match="stop raised") as caught:
            probe()
        assert caught.value is stop_error
    else:
        probe()
    assert calls == (["start", "stop"] if failure == "service" else ["start", "bridge", "stop"])


@pytest.mark.parametrize("mode", ["local", "http-only", "missing-local"])
def test_frozen_verifier_requires_local_mcp_probe_by_default(tmp_path, monkeypatch, mode):
    calls = []

    def local(root, *, check_mcp=False):
        assert check_mcp is True
        calls.append("local")
        if mode == "missing-local":
            raise ModuleNotFoundError("No module named 'jiuwen_memory_entry.local.service'")

    async def runtime(root, *, check_portal=False):
        assert check_portal is True
        calls.append("runtime")

    monkeypatch.setattr(verifier.sys, "frozen", True, raising=False)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(verifier, "import_module", lambda _name: None)
    monkeypatch.setattr(verifier, "verify_local_memory_bundle", local)
    monkeypatch.setattr(verifier, "verify_memory_runtime", runtime)

    args = ["--http-only"] if mode == "http-only" else []
    assert verifier.main(args) == (1 if mode == "missing-local" else 0)
    assert calls == (["runtime"] if mode == "http-only" else ["runtime", "local"])
    if mode == "missing-local":
        assert "jiuwen_memory_entry.local.service" in (tmp_path / "memory-bundle-check.log").read_text(encoding="utf-8")


def test_frozen_failure_preserves_diagnostics_without_logging(monkeypatch, tmp_path):
    def fail(module):
        assert module == "jiuwen_memory_entry.http_server.__main__"
        raise ModuleNotFoundError("No module named 'config_loader'")

    monkeypatch.setattr(verifier.sys, "frozen", True, raising=False)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(verifier, "import_module", fail)
    assert verifier.main([]) == 1
    assert "No module named 'config_loader'" in (tmp_path / "memory-bundle-check.log").read_text(encoding="utf-8")


def test_all_desktop_build_entries_verify_memory():
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    for name in (
        "build-exe.bat",
        "build-exe.ps1",
        "build-macos.sh",
        "build-electron-exe.ps1",
        "build-electron-exe.sh",
    ):
        assert "verify_memory_bundle.py" in (scripts / name).read_text(encoding="utf-8"), name


@pytest.mark.skipif(os.name != "nt", reason="Windows batch entry")
@pytest.mark.parametrize("exit_code", [0, 7])
def test_batch_memory_gate_stops_before_next_verifier(tmp_path, exit_code):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    source = (scripts / "build-exe.bat").read_text(encoding="utf-8")
    gate = source.split("echo Verifying frozen JiuwenMemory", 1)[1]
    gate = "echo Verifying frozen JiuwenMemory" + gate.split("echo Verifying frozen A2UI", 1)[0]
    (tmp_path / "uv.cmd").write_text(
        '@echo off\necho %* > invoked.txt\nexit /b %MEMORY_TEST_EXIT%\n', encoding="utf-8",
    )
    probe = tmp_path / "probe.cmd"
    probe.write_text('@echo off\n' + gate + '\necho passed > passed.txt\nexit /b 0\n', encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "MEMORY_TEST_EXIT": str(exit_code),
        "BUILD_DIST_DIR_NAME": "bundle with spaces",
        "BUILD_EXECUTABLE_NAME_WINDOWS": "backend.exe",
    })
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", str(probe)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        check=False,
    )
    assert result.returncode == (1 if exit_code else 0)
    assert (tmp_path / "passed.txt").exists() == (exit_code == 0)
    invocation = (tmp_path / "invoked.txt").read_text(encoding="utf-8")
    assert "--no-sync python scripts\\verify_memory_bundle.py --executable" in invocation
    assert f'"{tmp_path}\\dist\\bundle with spaces\\backend.exe"' in invocation
