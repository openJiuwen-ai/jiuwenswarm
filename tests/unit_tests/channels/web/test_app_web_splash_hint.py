"""The Web UI server answers the startup gate hint locally (Gateway F_12, F_16, S_09 section 4)."""

from __future__ import annotations

import http.client
import json
import threading
from functools import partial
from http.server import ThreadingHTTPServer

import pytest

from jiuwenswarm.channels.web import app_web
from jiuwenswarm.channels.web.app_web import _SpaStaticHandler
from agent_gateway.extensions_v2.config import GatewayExtensionConfig, load_gateway_config
from agent_gateway.extensions_v2.splash_hint import installed_splash_providers


def _install(root, package_id, items, *, versioned=True, domain="gateway"):
    directory = root / package_id / "1.0.0" if versioned else root / package_id
    directory.mkdir(parents=True)
    manifest = {
        "schemaVersion": 1, "package_type": "extension",
        "package": {"id": package_id, "version": "1.0.0", "domain": domain},
        "extensions": [{"id": "main", "runtime": "backend", "module": "extension.py"}],
        "ui": {"apiVersion": 1, "items": items},
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (directory / "extension.py").write_text("def create_extension():\n    raise AssertionError('not run')\n",
                                            encoding="utf-8")


def _slot(slot, **extra):
    return {"type": "web.slot.contribution", "id": f"item.{slot}", "slot": slot, **extra}


def test_candidates_follow_the_gateway_rules(tmp_path):
    config = GatewayExtensionConfig(install_dir=tmp_path / "pkgs", data_dir=tmp_path / "data")
    assert installed_splash_providers(config) == []
    _install(config.install_dir, "test.footer", [_slot("application.sidebar.footer")])
    # Text that only mentions the slot is not a declaration.
    _install(config.install_dir, "test.mention", [_slot("application.background", title="application.splash")])
    _install(config.install_dir, "test.agent", [_slot("application.splash")], domain="agentserver")
    _install(config.install_dir, "test.invalid", [_slot("application.splash", splash={"maxDurationMs": 10})])
    assert installed_splash_providers(config) == []
    _install(config.install_dir, "test.splash", [_slot("application.splash")], versioned=False)
    _install(config.install_dir, "test.off", [_slot("application.splash")])
    (tmp_path / "data" / "host").mkdir(parents=True)
    (tmp_path / "data" / "host" / "splash.json").write_text(json.dumps(
        {"version": 1, "installed": ["test.splash", "test.off"], "order": None, "disabled": ["test.off"]}))
    assert installed_splash_providers(config) == ["test.splash"]
    assert installed_splash_providers(GatewayExtensionConfig(enabled=False, install_dir=config.install_dir)) == []


def test_the_hint_uses_the_gateway_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    install_dir = load_gateway_config({}).install_dir
    seen = []
    monkeypatch.setattr("agent_gateway.extensions_v2.splash_hint.load_gateway_config",
                        lambda: seen.append(True) or GatewayExtensionConfig(install_dir=tmp_path / "custom"))
    _install(tmp_path / "custom", "test.splash", [_slot("application.splash")])
    assert app_web._splash_candidates() is True and seen == [True]
    assert install_dir != tmp_path / "custom"


def test_the_appearance_hint_follows_the_gateway_rules(tmp_path, monkeypatch):
    config = GatewayExtensionConfig(install_dir=tmp_path / "pkgs", data_dir=tmp_path / "data")
    monkeypatch.setattr("agent_gateway.extensions_v2.splash_hint.load_gateway_config", lambda: config)
    assert app_web._appearance_providers() is False
    # A splash, a mention in other text, an AgentServer package and a malformed declaration do not count.
    _install(config.install_dir, "test.splash", [_slot("application.splash")])
    _install(config.install_dir, "test.mention", [_slot("application.background", title="application.appearance")])
    _install(config.install_dir, "test.agent", [_slot("application.appearance")], domain="agentserver")
    _install(config.install_dir, "test.invalid", [_slot("application.appearance", splash={"skippable": True})])
    assert app_web._appearance_providers() is False
    _install(config.install_dir, "test.logo", [_slot("application.appearance")])
    assert app_web._appearance_providers() is True
    monkeypatch.setattr("agent_gateway.extensions_v2.splash_hint.load_gateway_config",
                        lambda: GatewayExtensionConfig(enabled=False, install_dir=config.install_dir))
    assert app_web._appearance_providers() is False


def test_an_unreadable_install_counts_as_no_appearance(monkeypatch):
    def broken(config=None):
        raise OSError("unreadable")

    monkeypatch.setattr("agent_gateway.extensions_v2.splash_hint.installed_appearance_providers", broken)
    assert app_web._appearance_providers() is False


def test_hint_is_served_by_the_web_server(tmp_path, monkeypatch):
    monkeypatch.setenv("EXTENSION_INSTALL_DIR", str(tmp_path / "no-packages"))
    monkeypatch.setattr(app_web, "_get_user_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(app_web, "_splash_candidates", lambda: True)
    monkeypatch.setattr(app_web, "_appearance_providers", lambda: False)

    class _Handler(_SpaStaticHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002 - base signature
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Handler, directory=str(tmp_path)))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        conn.request("GET", app_web.SPLASH_HINT_PATH)
        response = conn.getresponse()
        assert response.status == 200
        assert json.loads(response.read()) == {"candidates": True, "appearance": False, "webuiCandidates": False}
        conn.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_webui_hint_uses_the_current_publication_before_looking_at_installed_copies(tmp_path, monkeypatch):
    from jiuwenswarm.channels.web import webui_startup

    publication = tmp_path / "webui"
    index = publication / "releases" / ("a" * 64) / "index.json"
    index.parent.mkdir(parents=True)
    (publication / "current.json").write_text(json.dumps({
        "schemaVersion": 1, "indexUrl": "/webui/releases/" + "a" * 64 + "/index.json",
    }))
    monkeypatch.delenv(webui_startup.ELECTRON_ENV_FLAG, raising=False)
    monkeypatch.setattr(webui_startup, "resolve_install_dir", lambda *_: pytest.fail("must not rescan"))
    assert webui_startup.webui_splash_candidates(tmp_path) is None
    for views, expected in [([], False), ([{"slot": "application.splash", "splash": {"skippable": False}}], True)]:
        index.write_text(json.dumps({"schemaVersion": 1, "packages": [{"views": views}]}))
        assert webui_startup.webui_splash_candidates(tmp_path) is expected


def test_webui_hint_before_publication_only_reads_eligible_manifests(tmp_path, monkeypatch):
    from pathlib import Path

    from jiuwenswarm.channels.web import webui_startup
    from jiuwenswarm.server.runtime.marketplace.extension_install_state import ExtensionInstallRecord, ExtensionInstallState

    install_dir = tmp_path / "custom"
    monkeypatch.setenv("EXTENSION_INSTALL_DIR", str(install_dir))
    monkeypatch.setenv(webui_startup.ELECTRON_ENV_FLAG, "1")
    monkeypatch.setenv("JIUWENSWARM_RECOVERY_SESSION_ID", "new")
    publication = tmp_path / "webui"
    publication.mkdir()
    (publication / "current.json").write_text(json.dumps({
        "schemaVersion": 1, "indexUrl": "/webui/releases/" + "b" * 64 + "/index.json", "_desktopSession": "old",
    }))
    store = ExtensionInstallState.for_install_dir(install_dir)
    for version, slot in [("1.0.0", "application.menu"), ("2.0.0", "application.splash")]:
        directory = install_dir / "demo" / version
        directory.mkdir(parents=True)
        (directory / "manifest.json").write_text(json.dumps({
            "schemaVersion": 1, "package_type": "extension", "enable": True,
            "package": {"id": "demo", "domain": "webui", "version": version},
            "frontend": {"entry": "assets/main.js"},
            "ui": {"items": [_slot(slot, scope="application", renderer={"kind": "webui-tree"})]},
        }))
    monkeypatch.setattr(Path, "rglob", lambda *_: pytest.fail("must not enumerate assets"))
    assert webui_startup.webui_splash_candidates(tmp_path) is True
    assert not store.path.exists()
    for version in ("1.0.0", "2.0.0"):
        store.upsert(ExtensionInstallRecord(
            package_id="demo", version=version, domain="webui", origin="user", active=version == "1.0.0", enabled=True,
        ))
    assert webui_startup.webui_splash_candidates(tmp_path) is False
    store.mark("demo", version="1.0.0", enabled=False, active=False, status="disabled")
    assert webui_startup.webui_splash_candidates(tmp_path) is True
    store.mark("demo", version="2.0.0", enabled=False, active=False, status="disabled")
    assert webui_startup.webui_splash_candidates(tmp_path) is False
