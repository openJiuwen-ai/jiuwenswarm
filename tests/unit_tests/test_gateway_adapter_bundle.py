"""Regression checks for the frozen lazy-adapter startup gate."""
from pathlib import Path
from runpy import run_path
from shutil import copytree
from types import SimpleNamespace

import pytest

from jiuwenswarm.common import version as host
from scripts import verify_gateway_adapter_bundle as verifier
from scripts.build_config import BuildConfigError, sync_gateway_build_config


@pytest.fixture
def gateway_archives():
    module = ("agent_gateway.common._build_config", "old.py", "PYMODULE")
    data = ("agent_gateway/common/_build_config.py", "old.py", "DATA")
    return SimpleNamespace(pure=[module], datas=[data]), SimpleNamespace(pure=[module])


@pytest.mark.parametrize("separator", ["/", "\\"])
def test_sync_gateway_build_config_updates_both_archives_and_source(gateway_archives, separator):
    main, mcp = gateway_archives
    original = main.pure
    other = ("other", "other.py", "PYMODULE")
    main.pure.append(other)
    name = main.datas[0][0].replace("/", separator)
    main.datas = [(name, "old.py", "DATA")]

    sync_gateway_build_config(main, mcp, Path("host.py"))

    expected = ("agent_gateway.common._build_config", "host.py", "PYMODULE")
    assert main.pure == [expected, other]
    assert mcp.pure == [expected]
    assert main.datas == [(name, "host.py", "DATA")]
    assert original[0][1] == "old.py"


def test_gateway_without_build_config_uses_host_version_in_both_archives():
    module = "agent_gateway.common.version"
    entry = (module, "gateway.py", "PYMODULE")
    data = ("agent_gateway/common/version.py", "gateway.py", "DATA")
    main = SimpleNamespace(pure=[entry], datas=[data])
    mcp = SimpleNamespace(pure=[entry])

    sync_gateway_build_config(main, mcp, Path("host.py"))

    source = main.pure[0][1]
    assert main.pure == mcp.pure == [(module, source, "PYMODULE")]
    assert main.datas == [(data[0], source, "DATA")]

    frozen = run_path(source)
    assert frozen["__version__"] == host.__version__
    assert frozen["get_runtime_version"]() == host.get_runtime_version()
    assert frozen["get_runtime_version_label"]() == host.get_runtime_version_label()


@pytest.mark.parametrize("archive, field", [("main", "pure"), ("mcp", "pure"), ("main", "datas")])
def test_sync_gateway_build_config_rejects_missing_entry(gateway_archives, archive, field):
    main, mcp = gateway_archives
    getattr({"main": main, "mcp": mcp}[archive], field).clear()
    with pytest.raises(BuildConfigError) as error:
        sync_gateway_build_config(*gateway_archives, Path("host.py"))
    assert f"{archive}.{field}" in str(error.value)


def test_gateway_distribution_name_accepts_pypi_wheel(monkeypatch):
    def installed_version(name):
        if name == "openjiuwen-agent-gateway":
            return "0.1.1"
        raise verifier.PackageNotFoundError(name)

    monkeypatch.setattr(verifier, "version", installed_version)
    assert verifier.gateway_distribution_name() == "openjiuwen-agent-gateway"


def test_verifier_requires_a_frozen_process(monkeypatch):
    monkeypatch.setattr(verifier.sys, "frozen", False, raising=False)
    with pytest.raises(RuntimeError, match="frozen executable"):
        verifier.verify_gateway_adapter_bundle()


@pytest.mark.parametrize("missing", [False, True])
def test_verifier_resolves_lazy_exports_before_backend_import(monkeypatch, missing, tmp_path):
    monkeypatch.setattr(verifier.sys, "frozen", True, raising=False)
    exports = SimpleNamespace(__all__=["Adapter"], Adapter=object())
    if missing:
        del exports.Adapter
    imports = []
    def import_module(name):
        if name == "jiuwenswarm.server.runtime.gateway_adapter":
            return exports
        if name == "jiuwenswarm.common._build_config":
            return SimpleNamespace(VERSION="1.2.3.beta1")
        if name == "agent_gateway.common.version":
            return SimpleNamespace(__version__="1.2.3.beta1")
        imports.append(name)
    monkeypatch.setattr(verifier, "import_module", import_module)
    monkeypatch.setattr(verifier, "verify_gateway_extensions", lambda: imports.append("extensions"))
    if missing:
        with pytest.raises(AttributeError):
            verifier.verify_gateway_adapter_bundle()
        assert not imports
    else:
        verifier.verify_gateway_adapter_bundle()
        assert imports[0] == "jiuwenswarm.server.agent_ws_server"
        assert "agent_gateway.channel_manager.im_platforms.welink.welink_runtime" in imports
        assert "jiuwenswarm.gateway.channel_manager.web.rea_setup_handlers" in imports
        assert imports[-1] == "extensions"


def test_verifier_rejects_stale_gateway_version(monkeypatch):
    monkeypatch.setattr(verifier.sys, "frozen", True, raising=False)
    modules = {
        "jiuwenswarm.server.runtime.gateway_adapter": SimpleNamespace(__all__=[]),
        "jiuwenswarm.common._build_config": SimpleNamespace(VERSION="1.2.3.beta1"),
        "agent_gateway.common.version": SimpleNamespace(__version__="1.2.2"),
    }
    monkeypatch.setattr(verifier, "import_module", modules.get)
    with pytest.raises(RuntimeError, match="1[.]2[.]2 differs from host 1[.]2[.]3[.]beta1"):
        verifier.verify_gateway_adapter_bundle()


def test_spec_collects_lazy_gateway_modules():
    source = (Path(__file__).resolve().parents[2] / "scripts/jiuwenswarm.spec").read_text(encoding="utf-8")
    compact = "".join(source.split())
    assert 'collect_submodules("jiuwenswarm.server.runtime.gateway_adapter")' in compact
    assert compact.count("gateway_adapter_submodules=") == 1
    assert "+gateway_adapter_submodules" in compact
    assert '"jiuwenswarm.gateway.channel_manager.web.rea_setup_handlers",' in compact
    assert '"jiuwenswarm.gateway.channel_manager.web.speech_handlers",' in compact
    assert '"jiuwenswarm.common.service_errors",' in compact
    assert '"jiuwenswarm.common.speech",' in compact
    assert '"jiuwenswarm.runtime.tool_calls",' in compact
    assert '"jiuwenswarm.server.runtime.video_task.files",' in compact


def test_verifier_rejects_missing_rea_handler(monkeypatch):
    monkeypatch.setattr(verifier.sys, "frozen", True, raising=False)
    missing = "jiuwenswarm.gateway.channel_manager.web.rea_setup_handlers"

    def import_module(name):
        if name == "jiuwenswarm.server.runtime.gateway_adapter":
            return SimpleNamespace(__all__=[])
        if name == missing:
            raise ModuleNotFoundError(f"No module named '{name}'", name=name)

    monkeypatch.setattr(verifier, "import_module", import_module)
    with pytest.raises(ModuleNotFoundError) as error:
        verifier.verify_gateway_adapter_bundle()
    assert error.value.name == missing


@pytest.fixture
def gateway_extensions(tmp_path, monkeypatch):
    from agent_gateway.extensions.loader import ExtensionLoader

    monkeypatch.delenv(verifier._LEGACY_ADX_REQUIRED_ENV, raising=False)
    for name in ("agentos", "runtime_management_extension"):
        root = tmp_path / "extensions" / name
        root.mkdir(parents=True)
        (root / "extension.yaml").write_text(f"name: {name}\n", encoding="utf-8")
        (root / "provider.py").write_text("def register_extensions(registry): pass\n", encoding="utf-8")
        (root / "extension.py").write_text("from .provider import register_extensions\n", encoding="utf-8")
    modules = {
        "agent_gateway": SimpleNamespace(__file__=str(tmp_path / "__init__.py")),
        "agent_gateway.app_gateway": SimpleNamespace(),
        "agent_gateway.extensions.loader": SimpleNamespace(ExtensionLoader=ExtensionLoader),
    }
    monkeypatch.setattr(verifier, "import_module", modules.__getitem__)
    monkeypatch.setattr(verifier, "version", lambda name: "0.0.1")
    # The real loader creates aliases; keep them local to each test.
    for key in list(verifier.sys.modules):
        if key.startswith("agent_gateway.loaded_extension"):
            monkeypatch.delitem(verifier.sys.modules, key)
    yield tmp_path / "extensions"
    for key in list(verifier.sys.modules):
        if key.startswith("agent_gateway.loaded_extension"):
            del verifier.sys.modules[key]


@pytest.mark.filterwarnings("ignore:__package__ != __spec__.parent:ImportWarning")
def test_verifier_loads_physical_extensions_with_relative_imports(gateway_extensions):
    verifier.verify_gateway_extensions()
    prefix = "agent_gateway.loaded_extension."
    loaded = {
        name.removeprefix(prefix)
        for name in verifier.sys.modules
        if name.startswith(prefix) and "." not in name.removeprefix(prefix)
    }
    assert loaded == {"agentos", "runtime_management_extension"}
    for name in loaded:
        module = verifier.sys.modules[prefix + name]
        assert Path(module.__file__) == gateway_extensions / name / "extension.py"
        assert module.register_extensions is verifier.sys.modules[prefix + name + ".provider"].register_extensions


@pytest.mark.parametrize("filename", ["extension.yaml", "extension.py", "provider.py"])
@pytest.mark.filterwarnings("ignore:__package__ != __spec__.parent:ImportWarning")
def test_verifier_rejects_missing_extension_resources(gateway_extensions, filename):
    (gateway_extensions / "agentos" / filename).unlink()
    if filename == "provider.py":
        with pytest.raises(ModuleNotFoundError) as exc:
            verifier.verify_gateway_extensions()
        assert exc.value.name == "agent_gateway.loaded_extension.agentos.provider"
    else:
        with pytest.raises(RuntimeError, match="Missing frozen Gateway extension resource:") as exc:
            verifier.verify_gateway_extensions()
        assert str(gateway_extensions / "agentos" / filename) in str(exc.value)


def test_verifier_rejects_empty_extension_manifest(gateway_extensions):
    (gateway_extensions / "agentos" / "extension.yaml").write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Empty frozen Gateway extension manifest"):
        verifier.verify_gateway_extensions()


def test_verifier_rejects_missing_registration_entry(gateway_extensions):
    (gateway_extensions / "agentos" / "extension.py").write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match="registration entry"):
        verifier.verify_gateway_extensions()


@pytest.mark.parametrize(
    "source_file, bundled_adx",
    [(None, False), ("extension.yaml", True), ("extension.py", False)],
    ids=["current-gateway", "legacy-gateway", "missing-legacy-adx"],
)
@pytest.mark.filterwarnings("ignore:__package__ != __spec__.parent:ImportWarning")
def test_launcher_checks_adx_against_installed_gateway(gateway_extensions, monkeypatch, tmp_path, source_file, bundled_adx):
    installed = tmp_path / "installed"
    if source_file:
        adx = installed / "extensions" / "adx"
        adx.mkdir(parents=True)
        (adx / source_file).touch()
    if bundled_adx:
        copytree(gateway_extensions / "agentos", gateway_extensions / "adx")
    monkeypatch.setattr(verifier, "find_spec", lambda _: SimpleNamespace(submodule_search_locations=[str(installed)]))
    monkeypatch.setenv(verifier._LEGACY_ADX_REQUIRED_ENV, "0" if source_file else "1")

    def run(args, *, env, **kwargs):
        with monkeypatch.context() as child:
            child.setenv(verifier._LEGACY_ADX_REQUIRED_ENV, env[verifier._LEGACY_ADX_REQUIRED_ENV])
            if source_file and not bundled_adx:
                with pytest.raises(RuntimeError, match=r"adx.*extension.yaml"):
                    verifier.verify_gateway_extensions()
            else:
                verifier.verify_gateway_extensions()
                assert ("agent_gateway.loaded_extension.adx" in verifier.sys.modules) == bundled_adx
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(verifier.subprocess, "run", run)
    assert verifier.run_isolated(tmp_path / "workswarm.exe") == 0


@pytest.mark.parametrize("exit_code", [0, 7])
def test_launcher_isolates_before_windows_entry_imports(tmp_path, monkeypatch, caplog, exit_code):
    import sys

    user = tmp_path / "user"
    (user / "config").mkdir(parents=True)
    (user / "config" / "logging.yaml").write_text("invalid: [", encoding="utf-8")
    (user / "config" / ".env").write_text("USER_SETTING=keep\n", encoding="utf-8")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(user))
    monkeypatch.setenv("JIUWENSWARM_HOME", str(user))
    monkeypatch.setenv("AGENTOS_GATEWAY_LOG_DIR", str(user / "logs"))
    before = {p.relative_to(user): p.read_bytes() for p in user.rglob("*") if p.is_file()}
    original_env = verifier.os.environ.copy()
    original_cwd = Path.cwd()
    report = tmp_path / "isolated-root.txt"
    probe = tmp_path / "entry probe.py"
    entry = Path(__file__).resolve().parents[2] / "scripts" / "jiuwenswarm_exe_entry.py"
    probe.write_text(
        "import os, sys, runpy\nfrom pathlib import Path\n"
        f"sys.path[:] = {sys.path!r}\n"
        # Source Python has no PyInstaller pywin32 runtime hook.
        "if os.name == 'nt':\n    import pywintypes\n"
        "sys.frozen = True\n"
        # Execute the real entrypoint's top-level initialization, including
        # Windows npm setup, without dispatching a service or desktop window.
        f"runpy.run_path({str(entry)!r}, run_name='gateway_entry_probe')\n"
        "from scripts.verify_gateway_adapter_bundle import verify_gateway_extensions\n"
        "try:\n    verify_gateway_extensions()\n"
        "except Exception:\n"
        "    import traceback\n"
        "    Path(os.environ['JIUWENSWARM_DATA_DIR'], 'probe-error.log').write_text(traceback.format_exc(), encoding='utf-8')\n"
        "    raise\n"
        "from jiuwenswarm.common.paths import get_user_workspace_dir\n"
        "from agent_gateway.common.paths import get_config_dir\n"
        "root = Path(os.environ['JIUWENSWARM_DATA_DIR'])\n"
        "assert get_user_workspace_dir() == root\n"
        "assert get_config_dir() == root / 'config'\n"
        "assert Path.cwd() == root\n"
        "assert not (root / 'config/logging.yaml').exists()\n"
        "(root / 'config/.env').write_text('MIGRATED=1')\n"
        "(root / 'logs/agent').mkdir(parents=True, exist_ok=True)\n"
        "(root / 'logs/agent/probe.log').write_text('isolated failure evidence')\n"
        f"Path({str(report)!r}).write_text(str(root))\n"
        f"raise SystemExit({exit_code})\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(verifier, "__file__", str(probe))
    assert verifier.run_isolated(Path(sys.executable)) == exit_code
    if exit_code:
        assert "Frozen Gateway verification failed (exit 7)" in caplog.text
        assert "isolated failure evidence" in caplog.text
    else:
        assert all(record.name != verifier.__name__ for record in caplog.records)
    assert not Path(report.read_text()).exists()
    assert verifier.os.environ == original_env
    assert Path.cwd() == original_cwd
    assert before == {p.relative_to(user): p.read_bytes() for p in user.rglob("*") if p.is_file()}
