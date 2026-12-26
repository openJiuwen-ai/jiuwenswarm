from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from jiuwenswarm.common.version import __version__
from scripts.build_config import (
    BuildConfigError,
    find_drift,
    load_build_config,
    render_batch,
    render_runtime_python,
    render_shell,
    write_expected,
    write_build_metadata,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_build_metadata_uses_reproducible_release_date(monkeypatch, tmp_path: Path) -> None:
    # 2026-10-25 17:00 UTC is already October 26 on the release calendar.
    from datetime import datetime, timezone

    epoch = int(datetime(2026, 10, 25, 17, tzinfo=timezone.utc).timestamp())
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(epoch))
    path = tmp_path / "staging" / "build-metadata.json"
    write_build_metadata(path, "0.2.8.dev20261026")

    assert json.loads(path.read_text(encoding="utf-8")) == {
        "version": "0.2.8.dev20261026", "build_date": "2026-10-26",
    }


def test_builtin_webui_assets_change_the_backend_build_inputs(tmp_path):
    from jiuwenswarm.common.worker_build_identity import source_digest

    assets = tmp_path / "jiuwenswarm/resources/builtin_extension_pks/login/dist"
    assets.mkdir(parents=True)
    script = assets / "index.js"
    script.write_text("export const theme = 1", encoding="utf-8")
    first = source_digest(tmp_path)
    for name in (".env", ".env.local", ".env.test.json"):
        (assets / name).write_text("development", encoding="utf-8")
    assert source_digest(tmp_path) == first
    script.write_text("export const theme = 2", encoding="utf-8")
    assert source_digest(tmp_path) != first


def test_source_plugins_are_staged_with_digests_and_deleted_on_rebuild(tmp_path):
    from jiuwenswarm.extensions_v2.builtin_sources import directory_digest

    source = tmp_path / "checkout"
    assets = source / "login" / "assets"
    assets.mkdir(parents=True)
    (source / "login" / "manifest.json").write_text('{"package": {"id": "demo.login"}}', encoding="utf-8")
    script = assets / "view.js"
    script.write_text("export const value = 1", encoding="utf-8")
    cache = source / "login" / "__pycache__"
    cache.mkdir()
    (cache / "extension.pyc").touch()
    (source / "login" / ".env").write_text("local", encoding="utf-8")
    (assets / ".env.local").write_text("development", encoding="utf-8")
    (source / "legacy.zip").write_bytes(b"legacy")
    output = tmp_path / "wheel" / "resources"
    path = output / "build-metadata.json"
    staged = output / "builtin_extension_pks"
    write_build_metadata(path, "1.0.0", builtin_dir=source)
    first = json.loads(path.read_text(encoding="utf-8"))
    assert first["builtin_extensions"] == {"login": directory_digest(source / "login")}
    assert first["builtin_extensions"]["login"] == directory_digest(staged / "login")
    assert (staged / "login/assets/view.js").read_bytes() == script.read_bytes()
    assert (staged / "legacy.zip").read_bytes() == b"legacy"
    assert not (staged / "login/__pycache__").exists() and not (staged / "login/.env").exists()
    assert not (staged / "login/assets/.env.local").exists()
    assert not (source / "build-metadata.json").exists()
    script.write_text("export const value = 2", encoding="utf-8")
    (source / "legacy.zip").unlink()
    write_build_metadata(path, "1.0.0", builtin_dir=source)
    second = json.loads(path.read_text(encoding="utf-8"))
    assert first["builtin_extensions"] != second["builtin_extensions"]
    assert not (staged / "legacy.zip").exists()


def test_sdist_excludes_nested_plugin_development_files() -> None:
    from setuptools.command.egg_info import FileList

    plugin = Path("jiuwenswarm/resources/builtin_extension_pks/demo")
    assets = plugin / "client"
    keep = [plugin / "manifest.json", assets / "index.js"]
    ignored = [
        plugin / ".env", assets / ".env.local", assets / ".env.production",
        plugin / "node_modules/lib/index.js", assets / "node_modules/lib/index.js",
        assets / ".venv/bin/python", assets / ".git/config", assets / "__pycache__/module.pyc",
    ]
    files = FileList()
    files.files = [str(path) for path in keep + ignored]
    manifest = PROJECT_ROOT / "MANIFEST.in"
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if line.startswith(("prune ", "recursive-exclude ")) and "builtin_extension_pks" in line:
            files.process_template_line(line)
    assert set(files.files) == {str(path) for path in keep}


def test_build_cannot_replace_the_source_plugin_tree(tmp_path):
    source = tmp_path / "builtin_extension_pks"
    source.mkdir()
    original = source / "README.md"
    original.write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="overlap"):
        write_build_metadata(tmp_path / "build-metadata.json", "1.0.0", builtin_dir=source)
    assert original.read_text(encoding="utf-8") == "keep"


def test_harmony_staging_refreshes_plugins_without_changing_other_resources(tmp_path):
    _create_project_fixture(tmp_path)
    plugin = tmp_path / "jiuwenswarm/resources/builtin_extension_pks/demo"
    plugin.mkdir(parents=True)
    (plugin / "manifest.json").write_text('{"package": {"id": "demo"}}', encoding="utf-8")
    target = tmp_path / "hnp/lib/python3.12/site-packages/jiuwenswarm"
    staged = target / "resources/builtin_extension_pks"
    (staged / "removed").mkdir(parents=True)
    config = target / "resources/config.yaml"
    config.write_text("keep", encoding="utf-8")
    subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts/build_config.py"), "--root", str(tmp_path),
         "--stage-harmony-resources", str(target)],
        check=True,
    )
    assert (staged / "demo/manifest.json").read_bytes() == (plugin / "manifest.json").read_bytes()
    assert not (staged / "removed").exists() and config.read_text(encoding="utf-8") == "keep"
    metadata = json.loads((target / "resources/build-metadata.json").read_text(encoding="utf-8"))
    assert set(metadata["builtin_extensions"]) == {"demo"}


def test_build_metadata_rejects_invalid_reproducible_timestamp(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "invalid")
    with pytest.raises(ValueError):
        write_build_metadata(tmp_path / "build-metadata.json", "0.2.8")


def _create_project_fixture(root: Path, version: str = "1.2.3.beta4") -> None:
    (root / "packages/jiuwenswarm-tui").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        f"""[project]
name = "workswarm"
version = "{version}"

[project.optional-dependencies]
tui = ["stale-tui==0.0.0"]  # build-config: tui-dependency

[tool.uv.sources]
stale-tui = {{ path = "./packages/jiuwenswarm-tui" }}  # build-config: tui-source
""",
        encoding="utf-8",
    )
    (root / "packages/jiuwenswarm-tui/pyproject.toml").write_text(
        """[project]
name = "stale-tui"  # build-config: tui-name
version = "0.0.0"  # build-config: tui-version
""",
        encoding="utf-8",
    )


def test_repository_build_config_is_synchronized() -> None:
    config = load_build_config(PROJECT_ROOT)

    assert __version__ == config.version
    assert find_drift(PROJECT_ROOT) == []


def test_write_updates_only_python_runtime_and_static_package_metadata(tmp_path: Path) -> None:
    _create_project_fixture(tmp_path)

    changed = write_expected(tmp_path)

    assert set(changed) == {
        Path("pyproject.toml"),
        Path("packages/jiuwenswarm-tui/pyproject.toml"),
        Path("jiuwenswarm/common/_build_config.py"),
    }
    assert find_drift(tmp_path) == []

    root_pyproject = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    tui_pyproject = (tmp_path / "packages/jiuwenswarm-tui/pyproject.toml").read_text(encoding="utf-8")
    runtime_config = (tmp_path / "jiuwenswarm/common/_build_config.py").read_text(encoding="utf-8")
    assert 'tui = ["workswarm-tui==1.2.3.beta4"]' in root_pyproject
    assert 'workswarm-tui = { path = "./packages/jiuwenswarm-tui" }' in root_pyproject
    assert 'name = "workswarm-tui"' in tui_pyproject
    assert 'version = "1.2.3.beta4"' in tui_pyproject
    assert "VERSION = '1.2.3.beta4'" in runtime_config
    assert "DMG_FILENAME = 'WorkSwarm-1.2.3.beta4-macos.dmg'" in runtime_config


def test_check_detects_version_drift_before_write(tmp_path: Path) -> None:
    _create_project_fixture(tmp_path)
    write_expected(tmp_path)
    pyproject_path = tmp_path / "pyproject.toml"
    pyproject_path.write_text(
        pyproject_path.read_text(encoding="utf-8").replace(
            'version = "1.2.3.beta4"',
            'version = "9.8.7.beta6"',
            1,
        ),
        encoding="utf-8",
    )

    drift = find_drift(tmp_path)

    assert Path("packages/jiuwenswarm-tui/pyproject.toml") in drift
    assert Path("jiuwenswarm/common/_build_config.py") in drift
    write_expected(tmp_path)
    assert find_drift(tmp_path) == []


def test_unknown_distribution_name_requires_explicit_mapping(tmp_path: Path) -> None:
    _create_project_fixture(tmp_path)
    pyproject_path = tmp_path / "pyproject.toml"
    pyproject_path.write_text(
        pyproject_path.read_text(encoding="utf-8").replace(
            'name = "workswarm"',
            'name = "unmapped-product"',
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(BuildConfigError, match="no explicit product-name mapping"):
        load_build_config(tmp_path)


def test_shell_and_batch_values_are_emitted_directly_from_pyproject(tmp_path: Path) -> None:
    _create_project_fixture(tmp_path)
    config = load_build_config(tmp_path)

    shell = render_shell(config)
    batch = render_batch(config)

    assert "BUILD_VERSION=1.2.3.beta4" in shell
    assert "BUILD_DMG_FILENAME=WorkSwarm-1.2.3.beta4-macos.dmg" in shell
    assert 'set "BUILD_VERSION=1.2.3.beta4"' in batch
    assert 'set "BUILD_SETUP_FILENAME=WorkSwarm-1.2.3.beta4-windows.exe"' in batch
    assert render_runtime_python(config).count("1.2.3.beta4") >= 4


def test_packaging_consumers_use_the_central_build_config() -> None:
    consumers = {
        "scripts/build-macos.sh": 'build_config.py" --sync --emit-shell',
        "scripts/build-exe.ps1": 'build_config.py" --sync --emit-json',
        "scripts/build-exe.bat": "build_config.py --sync --emit-batch",
        "scripts/build-electron-exe.sh": 'build_config.py" --sync --emit-shell',
        "scripts/build-electron-exe.ps1": 'build_config.py" --sync --emit-json',
        "scripts/jiuwenswarm.spec": '"scripts", "build_config.py"',
    }
    for relative_path, expected in consumers.items():
        assert expected in (PROJECT_ROOT / relative_path).read_text(encoding="utf-8")

    installer = (PROJECT_ROOT / "scripts/installer.iss").read_text(encoding="utf-8")
    assert "#define MyAppVersion BuildVersion" in installer
    assert "build_vars.iss" not in installer

    root_pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    tui_pyproject = (PROJECT_ROOT / "packages/jiuwenswarm-tui/pyproject.toml").read_text(encoding="utf-8")
    assert "# build-config: tui-dependency" in root_pyproject
    assert "# build-config: tui-version" in tui_pyproject


@pytest.mark.parametrize(
    ("relative_path", "sync_command"),
    [
        ("scripts/build.sh", "uv sync"),
        ("scripts/build-macos.sh", "uv sync --extra dev"),
        ("scripts/build-exe.ps1", "uv sync --extra dev"),
        ("scripts/build-exe.bat", "uv sync --extra dev"),
        ("scripts/build-electron-exe.sh", "uv sync --locked --extra dev"),
        ("scripts/build-electron-exe.ps1", "uv sync --locked --extra dev"),
    ],
)
def test_official_build_wrappers_auto_sync_before_uv(
    relative_path: str,
    sync_command: str,
) -> None:
    script = (PROJECT_ROOT / relative_path).read_text(encoding="utf-8")
    lines = script.splitlines()
    config_line = next(
        index
        for index, line in enumerate(lines)
        if "build_config.py" in line
        and "--sync" in line
        and not line.lstrip().startswith(("#", "REM"))
    )
    dependency_line = next(
        index
        for index, line in enumerate(lines)
        if line.strip().startswith((sync_command, f"call {sync_command}"))
    )

    assert config_line < dependency_line
    assert "scripts/sync_version.py" not in script


@pytest.mark.parametrize(
    "relative_path",
    [
        "scripts/build-electron-exe.sh",
        "scripts/build-electron-exe.ps1",
    ],
)
def test_electron_build_config_sync_precedes_dependency_installation(
    relative_path: str,
) -> None:
    lines = (PROJECT_ROOT / relative_path).read_text(encoding="utf-8").splitlines()
    config_line = next(
        index
        for index, line in enumerate(lines)
        if "build_config.py" in line and "--sync" in line
    )
    dependency_lines = [
        index
        for index, line in enumerate(lines)
        if line.strip().startswith(("uv sync ", "npm install", "npm ci", "bun install"))
    ]

    assert dependency_lines
    assert all(config_line < dependency_line for dependency_line in dependency_lines)


def test_desktop_release_builds_exclude_optional_cli_dependencies() -> None:
    # The Windows builds bundle the cua extra: unlike the CLI runtimes there is
    # no on-demand installer for it, so a bundle without it cannot drive the
    # desktop at all. The macOS builds leave it out: cua has no macOS backend.
    expected_sync_commands = {
        "scripts/build-macos.sh": "uv sync --extra dev",
        "scripts/build-exe.ps1": "uv sync --extra dev --extra cua",
        "scripts/build-exe.bat": "uv sync --extra dev --extra cua",
        "scripts/build-electron-exe.sh": "uv sync --locked --extra dev",
        "scripts/build-electron-exe.ps1": (
            "uv sync --locked --extra dev --extra cua --python-platform x86_64-pc-windows-msvc"
        ),
    }
    for relative_path, expected_sync_command in expected_sync_commands.items():
        script = (PROJECT_ROOT / relative_path).read_text(encoding="utf-8")
        sync_commands = [
            line.strip().removeprefix("call ")
            for line in script.splitlines()
            if line.strip().removeprefix("call ").startswith("uv sync")
        ]

        assert sync_commands == [expected_sync_command]
        assert "--extra claude" not in script
        assert "--extra codex" not in script

    spec = (PROJECT_ROOT / "scripts/jiuwenswarm.spec").read_text(encoding="utf-8")
    # Optional CLI runtimes are not installed by the desktop build wrappers.
    # Keep them in PyInstaller's excludes as a second guard against bundling
    # packages that happen to exist in the developer's environment.
    spec_tree = ast.parse(spec)
    optional_cli_modules = {
        "claude_agent_sdk",
        "openai_codex",
        "codex_cli_bin",
    }

    excludes_assignment = next(
        (
            node
            for node in spec_tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "excludes"
                for target in node.targets
            )
        ),
        None,
    )
    assert excludes_assignment is not None, (
        "PyInstaller spec must define a top-level excludes list"
    )
    assert isinstance(excludes_assignment.value, ast.List)
    excluded_modules = {
        element.value
        for element in excludes_assignment.value.elts
        if isinstance(element, ast.Constant) and isinstance(element.value, str)
    }
    assert optional_cli_modules <= excluded_modules

    analyses = [
        node
        for node in ast.walk(spec_tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "Analysis"
    ]
    assert analyses
    for analysis in analyses:
        excludes_keyword = next(
            (keyword for keyword in analysis.keywords if keyword.arg == "excludes"),
            None,
        )
        assert excludes_keyword is not None
        assert isinstance(excludes_keyword.value, ast.Name)
        assert excludes_keyword.value.id == "excludes"


def test_electron_release_artifact_names_come_from_build_config() -> None:
    windows = (PROJECT_ROOT / "scripts/build-electron-exe.ps1").read_text(encoding="utf-8")
    installer = (PROJECT_ROOT / "scripts/installer-electron.iss").read_text(encoding="utf-8")
    macos = (PROJECT_ROOT / "scripts/build-electron-exe.sh").read_text(encoding="utf-8")

    assert "$BuildSetupBaseName = [string]$BuildConfig.setup_base_name" in windows
    assert "$BuildSetupFilename = [string]$BuildConfig.setup_filename" in windows
    assert "$InstallerFileName = $BuildSetupFilename" in windows
    assert '"/DBuildSetupBaseName=$BuildSetupBaseName"' in windows
    assert "OutputBaseFilename={#BuildSetupBaseName}" in installer
    assert "BUILD_APP_BUNDLE_NAME=" in macos
    assert "BUILD_DMG_FILENAME=" in macos
    assert 'APP_BUNDLE="$ELECTRON_APP_DIR/$BUILD_APP_BUNDLE_NAME"' in macos
    assert 'DMG_NAME="$BUILD_DMG_FILENAME"' in macos


def test_windows_installer_uses_workswarm_upgrade_identity() -> None:
    installer = (PROJECT_ROOT / "scripts/installer.iss").read_text(encoding="utf-8")

    assert installer.count("AppId=") == 1
    assert "AppId={{6DC96977-C194-44FE-812D-D4F0B576BD905}" in installer
    assert "B8F3A2D1-7E4C-4A9B-8D6F-1C2E3F4A5B6C" not in installer


def test_packaging_consumers_do_not_duplicate_canonical_version() -> None:
    version = load_build_config(PROJECT_ROOT).version
    consumers = (
        "scripts/build-macos.sh",
        "scripts/build-exe.ps1",
        "scripts/build-exe.bat",
        "scripts/installer.iss",
        "scripts/build-electron-exe.sh",
        "scripts/build-electron-exe.ps1",
        "scripts/installer-electron.iss",
        "scripts/jiuwenswarm.spec",
        "scripts/jiuwenswarm_exe_entry.py",
        "jiuwenswarm/channels/desktop/desktop_app.py",
        "jiuwenswarm/common/version.py",
    )

    for relative_path in consumers:
        assert version not in (PROJECT_ROOT / relative_path).read_text(encoding="utf-8"), relative_path


def test_build_config_does_not_own_lockfile_updates() -> None:
    source = (PROJECT_ROOT / "scripts/build_config.py").read_text(encoding="utf-8")

    assert "subprocess" not in source
    assert "uv lock" not in source


@pytest.mark.parametrize(
    ("option", "expected"),
    [
        ("--version", "version"),
        ("--name", "package_name"),
    ],
)
def test_cli_scalar_output_remains_prefix_free(option: str, expected: str) -> None:
    config = load_build_config(PROJECT_ROOT)

    result = subprocess.run(
        [sys.executable, "scripts/build_config.py", option],
        cwd=PROJECT_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )

    assert result.stdout == f"{getattr(config, expected)}\n"
    assert result.stderr == ""


def test_cli_json_output_remains_machine_readable() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/build_config.py", "--emit-json"],
        cwd=PROJECT_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )

    assert json.loads(result.stdout)["version"] == load_build_config(PROJECT_ROOT).version
    assert result.stderr == ""


def test_cli_sync_status_uses_stderr_without_log_prefix(tmp_path: Path) -> None:
    _create_project_fixture(tmp_path)

    result = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts/build_config.py"),
            "--root",
            str(tmp_path),
            "--sync",
            "--version",
        ],
        cwd=PROJECT_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )

    assert result.stdout == "1.2.3.beta4\n"
    assert result.stderr.replace("\\", "/").splitlines() == [
        "updated pyproject.toml",
        "updated packages/jiuwenswarm-tui/pyproject.toml",
        "updated jiuwenswarm/common/_build_config.py",
    ]
