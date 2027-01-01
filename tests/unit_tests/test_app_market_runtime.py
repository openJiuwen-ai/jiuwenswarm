"""Exercise real static app processes and failed-launch cleanup."""
import asyncio
import json
import os
import sys
import threading
import time
import urllib.request
import urllib.error
from urllib.parse import urlsplit

import psutil
import pytest

from jiuwenswarm.common import paths
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions.app_market.manager import AppMarketError, AppMarketManager
from jiuwenswarm.extensions.app_market.app_market.models import AppManifest, platform_key
from jiuwenswarm.extensions.app_market.app_market.skill_adapter import SkillAdapter
from jiuwenswarm.extensions.app_market.app_market.process_supervisor import ProcessSupervisor


async def _publish_bound_app(manager, page, source_session):
    app = await manager.publish_app(str(page), source_session)
    manifest = manager.storage.load_manifest(app["app_id"])
    manifest.project_id = "project"
    manifest.project_dir = str(page.parent)
    manifest.project_work_mode = "code"
    manager.storage.save_manifest(app["app_id"], manifest)
    return app


@pytest.mark.asyncio
async def test_app_crash_cancels_only_current_busy_npcs(tmp_path, monkeypatch):
    page = tmp_path / "app.html"
    page.write_text("<html></html>")
    manager = AppMarketManager(str(tmp_path / "market"), lambda sid: sid != "idle")
    app = await _publish_bound_app(manager, page, "session")
    cancelled = []

    async def request(method, params):
        if method == ReqMethod.PROJECT_GET_SESSIONS:
            assert params == {"project_id": "project"}
            npc = {"npc_session": True, "project_id": "project", "created_at": created}
            return True, {"sessions": [
                dict(npc, session_id="editor", npc_session=False),
                dict(npc, session_id="old", created_at=1),
                dict(npc, session_id="idle"),
                dict(npc, session_id="other", project_id="other"),
                dict(npc, session_id="active"),
            ]}
        assert method == ReqMethod.CHAT_CANCEL
        cancelled.append(params)
        return True, {"success": True}

    async def already_bound(manifest, project_request):
        pass

    monkeypatch.setattr(manager, "bind_app_project", already_bound)
    try:
        started = await manager.start_app(app["app_id"], project_request=request)
        instance = manager.service.get_instance(started["instance_id"])
        created = time.time()
        await asyncio.sleep(0.05)
        psutil.Process(instance.pid).kill()
        await asyncio.wait_for(manager._npc_watchers[instance.instance_id], timeout=6)
        assert cancelled == [{"session_id": "active", "intent": "cancel"}]
    finally:
        await manager.shutdown()


def test_static_app_start_open_stop_and_restart(tmp_path):
    async def scenario():
        page = tmp_path / "gomoku.html"
        page.write_text('<html><meta name="description" content="Play five in a row"><body>gomoku</body></html>')
        manager = AppMarketManager(str(tmp_path / "market"))
        app = await manager.publish_app(str(page), "session")
        manifest = manager.storage.load_manifest(app["app_id"])
        assert not manifest.requires_project and not manifest.project_id
        with pytest.raises(AppMarketError) as error:
            await manager.start_app(app["app_id"])
        assert error.value.code == "app_project_unavailable"
        assert manager._service.list_instances() == []

        project = {"project_id": "source-project", "project_dir": str(tmp_path), "work_mode": "code"}
        project_calls = []

        async def get_project(method, params):
            project_calls.append(method)
            if method == ReqMethod.PROJECT_LIST:
                return True, {"projects": [project]}
            if method == ReqMethod.PROJECT_INFO:
                assert params == {"project_id": "source-project", "include_hidden": True, "include_session_stats": False}
                return True, {"project": project}
            assert method == ReqMethod.SESSION_GET_METADATA and params["session_id"] == "session"
            return True, {"project_id": "source-project"}

        for _ in range(2):
            result = await manager.start_app(app["app_id"], project_request=get_project)
            try:
                assert result and result["state"] == "running"
                assert result["url"].endswith("/gomoku.html")
                assert b"gomoku" in urllib.request.urlopen(result["url"]).read()
                web_url = urlsplit(result["web_url"])
                assert web_url.hostname.startswith("workswarm-app-") and web_url.hostname.endswith(".localhost")
                assert web_url.path == "/gomoku.html"
                assert web_url.port == result["port"]
                active = next(item for item in manager.list_instances()["instances"] if item["state"] == "running")
                assert active["web_url"] == result["web_url"]
                instance = manager._service.get_instance(result["instance_id"])
                status_url = f"http://127.0.0.1:{instance.port}/_workswarm/status"
                with pytest.raises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(status_url)
                assert error.value.code == 401
                request = urllib.request.Request(status_url, headers={"Authorization": f"Bearer {instance.status_token}"})
                status = json.load(urllib.request.urlopen(request))
                assert status["instance_id"] == instance.instance_id
                assert status["app_id"] == app["app_id"]
                assert manager.storage.load_manifest(app["app_id"]).project_id == "source-project"
            finally:
                await manager.shutdown()
            assert not manager._service._supervisor.is_alive(instance.pid)
            assert not manager._service._port_manager.is_allocated(instance.port)
        assert manager.list_apps()["apps"][0]["description"] == "Play five in a row"
        assert project_calls == [ReqMethod.PROJECT_LIST, ReqMethod.SESSION_GET_METADATA, ReqMethod.PROJECT_INFO]
    asyncio.run(scenario())


def test_static_server_accepts_market_web_origin_only(tmp_path):
    async def scenario():
        page = tmp_path / "index.html"
        page.write_text("<html><body>web origin</body></html>")
        manager = AppMarketManager(str(tmp_path / "market"))
        app = await _publish_bound_app(manager, page, "session")
        started = await manager.start_app(app["app_id"])
        assert started and started["state"] == "running"
        web_url = urlsplit(started["web_url"])
        try:
            # The Web container opens the per-app *.localhost origin, so the
            # static server must serve that host while still rejecting others.
            request = urllib.request.Request(started["url"], headers={"Host": web_url.netloc})
            with urllib.request.urlopen(request) as response:
                assert response.status == 200
                assert b"web origin" in response.read()
            foreign = urllib.request.Request(
                started["url"], headers={"Host": f"evil.example:{started['port']}"}
            )
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(foreign)
            assert error.value.code == 403
        finally:
            await manager.shutdown()
    asyncio.run(scenario())


def test_failed_spawn_releases_port_and_records_failure(tmp_path):
    async def scenario():
        manager = AppMarketManager(str(tmp_path / "market"))
        manifest = AppManifest(app_id="broken", name="broken", version="1", run_type="managed",
            start_script={platform_key(): "missing-command"}, work_dir=str(tmp_path), default_port=18991,
            project_id="project", project_dir=str(tmp_path), project_work_mode="code")
        manager._service._storage.save_manifest("broken", manifest)
        assert await manager.start_app("broken") is None
        assert not manager._service._port_manager.is_allocated(18991)
        instance = manager._service.list_instances()[0]
        assert instance.state == "stopped"
        assert instance.detail
    asyncio.run(scenario())


@pytest.mark.asyncio
async def test_application_output_appends_to_its_working_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config_dir.joinpath("config.yaml").write_text(
        "logging:\n  level: WARNING\n  unified_dir: app-logs\n",
        encoding="utf-8",
    )
    paths.reset_path_caches()
    work_dir = tmp_path / "app"
    work_dir.mkdir()
    log_file = work_dir / "app.log"
    log_file.write_text("previous output\n", encoding="utf-8")
    script = work_dir / "app.py"
    script.write_text(
        "import os\n"
        "import sys\n"
        "from pathlib import Path\n"
        "assert Path(os.environ['WORKSWARM_APP_LOG']).resolve() == Path.cwd() / 'app.log'\n"
        "print('application stdout', flush=True)\n"
        "print('application stderr', file=sys.stderr, flush=True)\n",
        encoding="utf-8",
    )
    supervisor = ProcessSupervisor()
    pid = None
    try:
        pid = await supervisor.start(str(script), sys.executable, [], os.environ.copy(), str(work_dir), 0)
        process = supervisor._processes[pid]
        assert await asyncio.to_thread(process.wait, 15) == 0
        assert log_file.read_text(encoding="utf-8").splitlines() == [
            "previous output",
            "application stdout",
            "application stderr",
        ]
        assert list(tmp_path.rglob("app.log")) == [log_file]
    finally:
        if pid in supervisor._processes:
            await supervisor.stop(pid)
        paths.reset_path_caches()


def test_powershell_script_uses_shell_even_with_application_interpreter():
    command = ProcessSupervisor.script_command("scripts/start.ps1", "python", ["arg"])
    assert command == ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", "scripts/start.ps1", "arg"]


def test_legacy_static_scripts_are_upgraded_without_overwriting_custom_scripts(tmp_path):
    adapter = SkillAdapter()
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    pk = platform_key()
    suffix = "ps1" if pk == "windows" else "sh"
    path = scripts / f"start.{suffix}"
    legacy = adapter._legacy_windows_start if pk == "windows" else adapter._legacy_unix_start
    path.write_text(legacy("static", "pull"), encoding="utf-8")
    manifest = AppManifest(app_id="old", name="old", version="1", run_type="static", work_dir=str(tmp_path),
        start_script={pk: f"scripts/start.{suffix}"})
    adapter.upgrade_static_scripts(manifest)
    assert "WORKSWARM_STATIC_SERVER" in path.read_text()
    if pk == "windows":
        updated = path.read_text(encoding="utf-8")
        # The wrapper must keep the application's own stdout/stderr in app.log.
        assert "& $env:WORKSWARM_PYTHON $appServer" in updated
        assert "exit $LASTEXITCODE" in updated
        for template in (
            adapter._previous_windows_static_start(),
            adapter._processinfo_windows_static_start(),
        ):
            path.write_text(template, encoding="utf-8-sig")
            adapter.upgrade_static_scripts(manifest)
            assert path.read_text(encoding="utf-8-sig") == updated
    path.write_text("custom-server")
    adapter.upgrade_static_scripts(manifest)
    assert path.read_text() == "custom-server"


def test_hub_start_script_accepts_known_wrappers_only(tmp_path):
    adapter = SkillAdapter()
    pk = platform_key()
    suffix = "ps1" if pk == "windows" else "sh"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    path = scripts / f"start.{suffix}"
    manifest = AppManifest(app_id="hub", name="hub", version="1", run_type="static", work_dir=str(tmp_path),
        start_script={pk: f"scripts/start.{suffix}"})
    current = adapter._generate_windows_start if pk == "windows" else adapter._generate_unix_start
    path.write_text(current("static", "pull"), encoding="utf-8")
    assert adapter.has_generated_static_start(manifest)
    if pk == "windows":
        # Installed wrappers stay startable until the next start migrates them.
        for template in (
            adapter._processinfo_windows_static_start(),
            adapter._previous_windows_static_start(),
        ):
            path.write_text(template, encoding="utf-8")
            assert adapter.has_generated_static_start(manifest)
    path.write_text(current("static", "pull") + "Start-Process calc.exe\n", encoding="utf-8")
    assert not adapter.has_generated_static_start(manifest)


def test_invalid_hub_configuration_maps_to_a_market_error(monkeypatch):
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "http://hub.example.com")
    monkeypatch.delenv("TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP", raising=False)
    with pytest.raises(AppMarketError) as error:
        AppMarketManager._hub_port()
    assert error.value.code == "hub_unavailable"


def test_unknown_instance_and_application_report_not_found(tmp_path):
    async def scenario():
        manager = AppMarketManager(str(tmp_path / "market"))
        with pytest.raises(AppMarketError) as stop_error:
            await manager.stop_app("00000000-0000-0000-0000-000000000000", "")
        assert stop_error.value.code == "not_found"
        with pytest.raises(AppMarketError) as delete_error:
            await manager.delete_app("local-missing", "")
        assert delete_error.value.code == "not_found"
    asyncio.run(scenario())


def test_unconfirmed_readiness_is_failure_and_releases_resources(tmp_path, monkeypatch):
    async def scenario():
        page = tmp_path / "app.html"
        page.write_text("<html>hello</html>")
        manager = AppMarketManager(str(tmp_path / "market"))
        app = await _publish_bound_app(manager, page, "session")
        manifest_path = tmp_path / "market" / "apps" / app["app_id"] / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["startup_timeout_seconds"] = 300
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        assert manager.list_apps()["apps"][0]["startup_timeout_seconds"] == 300

        async def unconfirmed(instance, manifest, timeout):
            assert timeout == 300
            return False
        monkeypatch.setattr(manager._service, "_wait_for_running", unconfirmed)
        assert await manager.start_app(app["app_id"]) is None
        instance = manager._service.list_instances()[0]
        assert instance.state == "stopped"
        assert not manager._service._supervisor.is_alive(instance.pid)
        assert not manager._service._port_manager.is_allocated(instance.port)
        assert manager.start_error(app["app_id"])
    asyncio.run(scenario())


def test_cancelled_start_cleans_up_before_retry_even_when_cancelled_again(tmp_path, monkeypatch):
    async def scenario():
        page = tmp_path / "app.html"
        page.write_text("<html>hello</html>", encoding="utf-8")
        manager = AppMarketManager(str(tmp_path / "market"))
        app_id = (await _publish_bound_app(manager, page, "session"))["app_id"]
        service = manager._service
        waiting, cleaning, resume = asyncio.Event(), asyncio.Event(), asyncio.Event()
        wait_for_running = service._wait_for_running
        cleanup_instance = service._cleanup_instance

        async def never_ready(instance, manifest, timeout):
            waiting.set()
            await asyncio.Future()

        async def pause_cleanup(instance, manifest):
            cleaning.set()
            await resume.wait()
            return await cleanup_instance(instance, manifest)

        monkeypatch.setattr(service, "_wait_for_running", never_ready)
        monkeypatch.setattr(service, "_cleanup_instance", pause_cleanup)
        start = asyncio.create_task(manager.start_app(app_id, owner_id="user"))
        await asyncio.wait_for(waiting.wait(), 5)
        previous = service.list_instances()[0]
        assert service._supervisor.is_alive(previous.pid)
        assert await wait_for_running(previous, service.get_app(app_id), timeout=5)
        start.cancel()
        await asyncio.wait_for(cleaning.wait(), 5)
        start.cancel()
        retry = asyncio.create_task(manager.start_app(app_id, owner_id="user"))
        await asyncio.sleep(0)
        assert not retry.done()
        assert len(service.list_instances()) == 1
        monkeypatch.setattr(service, "_wait_for_running", wait_for_running)
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await start
        assert service.get_instance(previous.instance_id).state == "stopped"
        assert not service._supervisor.is_alive(previous.pid)
        replacement = await asyncio.wait_for(retry, 10)
        assert replacement and replacement["port"] == previous.port
        assert await manager.stop_app(previous.instance_id, owner_id="user")
        assert service.get_instance(replacement["instance_id"]).state == "running"
        assert service._port_manager.is_allocated(previous.port)
        # A cleanup already in flight can still reach release after the retry.
        service._port_manager.release(previous.port, previous.instance_id)
        assert service._port_manager.is_allocated(previous.port)
        assert await manager.stop_app(replacement["instance_id"], owner_id="user")
        assert not service._port_manager.is_allocated(previous.port)

    asyncio.run(scenario())


def test_readiness_rejects_another_instance_status(tmp_path, monkeypatch):
    from jiuwenswarm.extensions.app_market.app_market.models import AppInstance, InstanceStatus
    async def scenario():
        manager = AppMarketManager(str(tmp_path / "market"))
        async def unrelated(*args):
            return InstanceStatus(app_id="other", instance_id="other", seq=1, state="running")
        monkeypatch.setattr(manager._service._status_manager, "poll_pull", unrelated)
        instance = AppInstance(instance_id="own", app_id="own", port=1234, status_token="token")
        manifest = AppManifest(app_id="own", name="own", version="1", run_type="static")
        assert not await manager._service._wait_for_running(instance, manifest, timeout=0.01)
    asyncio.run(scenario())


def test_legacy_app_description_falls_back_to_html_title(tmp_path):
    page = tmp_path / "gomoku.html"
    page.write_text("<html><title>Gomoku AI battle</title></html>")
    manager = AppMarketManager(str(tmp_path / "market"))
    manifest = AppManifest(app_id="old", name="gomoku", version="1", run_type="static",
        page_entry_path=page.name, work_dir=str(tmp_path))
    manager._service._storage.save_manifest("old", manifest)
    assert manager.list_apps()["apps"][0]["description"] == "Gomoku AI battle"


def test_market_assigns_non_conflicting_ports_and_injects_gateway_config(tmp_path):
    import socket
    async def run():
        pages = []
        for name in ("first.html", "second.html"):
            page = tmp_path / name
            page.write_text("<html>app</html>")
            pages.append(page)
        manager=AppMarketManager(str(tmp_path/"market"))
        manager._service.configure_gateway(gateway_port=25001,web_port=25000, gateway_host="127.0.0.1")
        first = await _publish_bound_app(manager, pages[0], "source")
        second = await _publish_bound_app(manager, pages[1], "source")
        blocker=socket.socket();blocker.bind(("127.0.0.1",0));blocker.listen()
        manifest=manager._service.get_app(first["app_id"]);manifest.default_port=blocker.getsockname()[1]
        manager._service._storage.save_manifest(manifest.app_id,manifest)
        captured=[]
        original=manager._service._supervisor.start
        async def start(**kwargs):
            captured.append(kwargs["env"])
            return await original(**kwargs)
        manager._service._supervisor.start=start
        try:
            one=await manager.start_app(first["app_id"])
            two=await manager.start_app(second["app_id"])
            repeated=await manager.start_app(first["app_id"])
            assert one and two and one["port"]!=two["port"]!=manifest.default_port
            # Starting the same app twice is idempotent: the second call must
            # reuse the running instance instead of creating another server.
            assert repeated["instance_id"] == one["instance_id"]
            assert repeated["port"] == one["port"]
            assert len(captured) == 2
            for env,result in zip(captured,[one,two]):
                assert env["WORKSWARM_APP_PORT"]==str(result["port"])
                assert env["WORKSWARM_APP_HOST"]=="127.0.0.1"
                assert env["WORKSWARM_APP_URL"]==f"http://127.0.0.1:{result['port']}"
                assert env["WORKSWARM_GATEWAY_PORT"]=="25001"
                assert env["WORKSWARM_GATEWAY_API_URL"]=="ws://127.0.0.1:25000/ws"
                assert env["WORKSWARM_GATEWAY_URL"]=="ws://127.0.0.1:25001/tui"
                assert env["WORKSWARM_SOURCE_SESSION"] == "source"
                instance = manager._service.get_instance(result["instance_id"])
                assert manager._service._instance_env(instance)["WORKSWARM_SOURCE_SESSION"] == "source"
        finally:
            blocker.close();await manager.shutdown()
    asyncio.run(run())


def test_personal_repeated_start_reuses_one_instance(tmp_path):
    """Empty owner is the personal-edition identity; starts stay idempotent."""
    async def run():
        page = tmp_path / "personal.html"
        page.write_text("<html>personal</html>")
        manager = AppMarketManager(str(tmp_path / "market"))
        app = await _publish_bound_app(manager, page, "source")
        try:
            one = await manager.start_app(app["app_id"])
            two = await manager.start_app(app["app_id"])
            assert one and two
            assert two["instance_id"] == one["instance_id"]
            assert len(manager._service.list_instances(app["app_id"])) == 1
        finally:
            await manager.shutdown()
    asyncio.run(run())


def test_market_does_not_invent_gateway_address_when_not_injected(tmp_path):
    manager = AppMarketManager(str(tmp_path / "market"))
    manager._service.configure_gateway(gateway_port=None, web_port=25000, gateway_host=None)
    assert manager._service._gateway_env() == {}
    manager._service.configure_gateway(gateway_port=25001, web_port=25000, gateway_host=None)
    assert manager._service._gateway_env() == {}
    manager._service.configure_gateway(gateway_port=25001, web_port=None, gateway_host="127.0.0.1")
    assert manager._service._gateway_env() == {}


def test_market_reuses_running_instance_for_same_owner_and_app(tmp_path):
    async def run():
        page = tmp_path / "app.html"
        page.write_text("<html>app</html>")
        manager = AppMarketManager(str(tmp_path / "market"))
        app = await _publish_bound_app(manager, page, "source")
        try:
            one = await manager.start_app(app["app_id"], owner_id="owner")
            two = await manager.start_app(app["app_id"], owner_id="owner")
            assert one and two
            assert one["instance_id"] == two["instance_id"]
            assert len(manager._service.list_instances(app["app_id"])) == 1
        finally:
            await manager.shutdown()

    asyncio.run(run())


def test_shutdown_endpoint_requires_token_and_stops_the_static_server(tmp_path):
    async def scenario():
        page = tmp_path / "gomoku.html"
        page.write_text("<html><body>gomoku</body></html>")
        manager = AppMarketManager(str(tmp_path / "market"))
        app = await _publish_bound_app(manager, page, "session")
        started = await manager.start_app(app["app_id"])
        assert started and started["state"] == "running"
        instance = manager._service.get_instance(started["instance_id"])
        shutdown_url = f"http://127.0.0.1:{instance.port}/_workswarm/shutdown"
        try:
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(urllib.request.Request(shutdown_url, method="POST"))
            assert error.value.code == 401
            request = urllib.request.Request(shutdown_url, headers={"Authorization": f"Bearer {instance.status_token}"}, method="POST")
            with urllib.request.urlopen(request) as resp:
                assert resp.status == 200
            # The server exits by itself after accepting the shutdown request;
            # no stop_app/force-kill is involved up to this point.
            await asyncio.sleep(2)
            assert not manager._service._supervisor.is_alive(instance.pid)
            assert await manager.stop_app(instance.instance_id)
            assert manager._service.get_instance(instance.instance_id).state == "stopped"
            assert not manager._service._port_manager.is_allocated(instance.port)
        finally:
            await manager.shutdown()
    asyncio.run(scenario())


def test_stop_app_requests_graceful_shutdown_before_killing(tmp_path):
    async def scenario():
        page = tmp_path / "gomoku.html"
        page.write_text("<html><body>gomoku</body></html>")
        manager = AppMarketManager(str(tmp_path / "market"))
        app = await _publish_bound_app(manager, page, "session")
        started = await manager.start_app(app["app_id"])
        instance = manager._service.get_instance(started["instance_id"])
        # Hold the Popen so the exit code survives supervisor cleanup tracking.
        popen = manager._service._supervisor._processes[instance.pid]
        assert await manager.stop_app(instance.instance_id)
        # Exit code 0 proves the wrapper exited by itself (graceful); a
        # TerminateJobObject/taskkill force-kill would exit with code 1.
        assert popen.poll() == 0
        assert not manager._service._supervisor.is_alive(instance.pid)
    asyncio.run(scenario())


def test_stop_app_falls_back_to_force_kill_without_shutdown_endpoint(tmp_path, monkeypatch):
    async def scenario():
        page = tmp_path / "gomoku.html"
        page.write_text("<html><body>gomoku</body></html>")
        manager = AppMarketManager(str(tmp_path / "market"))
        app = await _publish_bound_app(manager, page, "session")
        started = await manager.start_app(app["app_id"])
        instance = manager._service.get_instance(started["instance_id"])
        popen = manager._service._supervisor._processes[instance.pid]
        calls = []

        async def unavailable(port, token):
            calls.append((port, token))
            return False

        monkeypatch.setattr(manager._service._status_manager, "request_shutdown", unavailable)
        assert await manager.stop_app(instance.instance_id)
        assert calls == [(instance.port, instance.status_token)]
        assert not manager._service._supervisor.is_alive(instance.pid)
        assert popen.poll() not in (None, 0)
        assert not manager._service._port_manager.is_allocated(instance.port)
        assert manager._service.get_instance(instance.instance_id).state == "stopped"
    asyncio.run(scenario())


def test_static_pages_are_served_uncached(tmp_path):
    async def scenario():
        # The market reuses ports across apps (both default to 8080); a
        # heuristically cached page would render the previous app under the
        # new app's URL, so every response must forbid caching.
        page = tmp_path / "gomoku.html"
        page.write_text("<html><body>gomoku</body></html>")
        manager = AppMarketManager(str(tmp_path / "market"))
        app = await _publish_bound_app(manager, page, "session")
        started = await manager.start_app(app["app_id"])
        assert started and started["state"] == "running"
        try:
            with urllib.request.urlopen(started["url"]) as resp:
                assert resp.status == 200
                assert resp.headers.get("Cache-Control") == "no-store"
        finally:
            await manager.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize("disable_job", [False, True])
def test_graceful_stop_reclaims_children_after_parent_exits(tmp_path, monkeypatch, disable_job):
    from jiuwenswarm.extensions.app_market.app_market import process_supervisor

    if disable_job:
        if sys.platform != "win32":
            pytest.skip("The non-Job fallback is Windows-specific")
        monkeypatch.setattr(process_supervisor, "_HAS_WIN32JOB", False)

    async def scenario():
        page = tmp_path / "index.html"
        page.write_text("<html>review</html>")
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        (scripts / "app_server.py").write_text(
            "import os, pathlib, runpy, subprocess, sys\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            "pathlib.Path('child.pid').write_text(str(child.pid))\n"
            "runpy.run_path(os.environ['WORKSWARM_STATIC_SERVER'], run_name='__main__')\n"
        )
        manager = AppMarketManager(str(tmp_path / "market"))
        child = None
        try:
            app = await _publish_bound_app(manager, page, "session")
            started = await manager.start_app(app["app_id"])
            assert started and started["state"] == "running"
            instance = manager._service.get_instance(started["instance_id"])
            popen = manager._service._supervisor._processes[instance.pid]
            child = psutil.Process(int((tmp_path / "child.pid").read_text()))
            assert child.is_running()
            assert await manager.stop_app(instance.instance_id)
            assert popen.poll() == 0
            assert not child.is_running() or child.status() == psutil.STATUS_ZOMBIE
            assert manager._service.get_instance(instance.instance_id).state == "stopped"
            assert not manager._service._port_manager.is_allocated(instance.port)
        finally:
            if child is not None and child.is_running():
                try:
                    child.kill()
                except psutil.NoSuchProcess:
                    pass
            await manager.shutdown()

    asyncio.run(scenario())


def test_force_kill_runs_taskkill_off_event_loop(monkeypatch):
    from jiuwenswarm.extensions.app_market.app_market import process_supervisor

    supervisor = ProcessSupervisor()
    seen = {}

    def fake_run(*args, **kwargs):
        seen["thread"] = threading.current_thread()
        seen["argv"] = args[0]
        return None

    monkeypatch.setattr(process_supervisor, "_is_windows", lambda: True)
    monkeypatch.setattr(process_supervisor, "_HAS_WIN32JOB", False)
    monkeypatch.setattr(process_supervisor.subprocess, "run", fake_run)

    asyncio.run(supervisor.force_kill(4321))

    assert seen["argv"][1:] == ["/F", "/T", "/PID", "4321"]
    assert seen["thread"] is not threading.main_thread()


def test_wait_for_running_uses_bounded_backoff_and_clamps_to_timeout(tmp_path, monkeypatch):
    from jiuwenswarm.extensions.app_market.app_market import market_service
    from jiuwenswarm.extensions.app_market.app_market.models import AppInstance

    async def scenario():
        manager = AppMarketManager(str(tmp_path / "market"))
        service = manager._service
        now = [0.0]
        delays: list[float] = []
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "time", lambda: now[0])

        async def fake_sleep(delay: float) -> None:
            delays.append(round(delay, 6))
            now[0] += delay

        async def pending_pull(*_args):
            return None

        monkeypatch.setattr(market_service.asyncio, "sleep", fake_sleep)
        monkeypatch.setattr(service._status_manager, "poll_pull", pending_pull)
        instance = AppInstance(instance_id="inst-1", app_id="app-1", port=1234, status_token="tok")
        manifest = AppManifest(app_id="app-1", name="app-1", version="1", run_type="static")

        assert not await service._wait_for_running(instance, manifest, timeout=3.0)
        assert delays == [0.05, 0.1, 0.2, 0.4, 0.8, 1.0, 0.45]

        # A sub-interval timeout must not overshoot its deadline.
        now[0] = 0.0
        delays.clear()
        assert not await service._wait_for_running(instance, manifest, timeout=0.01)
        assert delays == [0.01]

    asyncio.run(scenario())


def test_graceful_shutdown_uses_bounded_backoff(tmp_path, monkeypatch):
    from jiuwenswarm.extensions.app_market.app_market import market_service
    from jiuwenswarm.extensions.app_market.app_market.models import AppInstance

    async def scenario():
        manager = AppMarketManager(str(tmp_path / "market"))
        service = manager._service
        now = [0.0]
        delays: list[float] = []
        checks = [0]
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "time", lambda: now[0])

        async def fake_sleep(delay: float) -> None:
            delays.append(round(delay, 6))
            now[0] += delay

        async def ok_shutdown(*_args):
            return True

        def fake_is_alive(_pid: int) -> bool:
            checks[0] += 1
            return checks[0] <= 6

        monkeypatch.setattr(market_service.asyncio, "sleep", fake_sleep)
        monkeypatch.setattr(service._status_manager, "request_shutdown", ok_shutdown)
        monkeypatch.setattr(service._supervisor, "track_children", lambda _pid: None)
        monkeypatch.setattr(service._supervisor, "is_alive", fake_is_alive)
        instance = AppInstance(instance_id="inst-1", app_id="app-1", pid=9999, port=1234, status_token="tok")

        await service._graceful_shutdown(instance)
        assert delays == [0.02, 0.04, 0.08, 0.16, 0.25]

    asyncio.run(scenario())


def test_supervisor_stop_uses_bounded_backoff_and_clamps_to_timeout(monkeypatch):
    from jiuwenswarm.extensions.app_market.app_market import process_supervisor

    async def scenario():
        supervisor = ProcessSupervisor()
        now = [0.0]
        delays: list[float] = []
        checks = [0]
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "time", lambda: now[0])

        async def fake_sleep(delay: float) -> None:
            delays.append(round(delay, 6))
            now[0] += delay

        def fake_is_alive(_pid: int) -> bool:
            checks[0] += 1
            return checks[0] <= 7

        async def fake_finish_stop(_pid: int) -> bool:
            return True

        monkeypatch.setattr(process_supervisor.asyncio, "sleep", fake_sleep)
        monkeypatch.setattr(supervisor, "track_children", lambda _pid: None)
        monkeypatch.setattr(supervisor, "is_alive", fake_is_alive)
        monkeypatch.setattr(supervisor, "_finish_stop", fake_finish_stop)
        if sys.platform == "win32":
            async def fake_force_kill(_pid: int) -> None:
                return None

            monkeypatch.setattr(supervisor, "force_kill", fake_force_kill)
        else:
            monkeypatch.setattr(process_supervisor.os, "killpg", lambda *_args: None)

        assert await supervisor.stop(pid=9999, timeout=1.0)
        assert delays == [0.02, 0.04, 0.08, 0.16, 0.32, 0.38]

    asyncio.run(scenario())
