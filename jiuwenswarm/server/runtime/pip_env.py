# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Isolated runtime venv for user/agent pip installs under the user workspace."""

from __future__ import annotations

import configparser
import functools
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from jiuwenswarm.common.pip_isolation_patterns import FALLBACK_PIP_MUTATION_RE
from jiuwenswarm.common.utils import get_user_workspace_dir

logger = logging.getLogger(__name__)

_DEFAULT_VENV_DIRNAME = "isolation_venv"
_venv_lock = threading.Lock()
_venv_ready: Path | None = None
_venv_ready_stamp: tuple[int, int, int, int] | None = None
_import_path_ready = False

_PIP_MUTATION_VERBS = frozenset({"install", "uninstall"})
_UV_MUTATION_VERBS = frozenset({"install", "uninstall", "sync"})
_PYTHON_EXE_RE = re.compile(r"^python3?(?:\.\d+)?(?:\.exe)?$")
_PIP_EXE_RE = re.compile(r"^pip3?(?:\.\d+)?(?:\.exe)?$")
_PY_LAUNCHER_VERSION_FLAG_RE = re.compile(r"^-\d+(?:\.\d+)?$")
_PS_GUARD_MARKER = "$env:PIP_REQUIRE_VIRTUALENV = '1'"
_FALLBACK_PIP_MUTATION_RE = FALLBACK_PIP_MUTATION_RE
_MAX_WRAPPER_DEPTH = 8
_PIP_GLOBAL_VALUE_OPTIONS = frozenset(
    {
        "--python",
        "--log",
        "--log-file",
        "--proxy",
        "--retries",
        "--timeout",
        "--exists-action",
        "--trusted-host",
        "--cert",
        "--client-cert",
        "--cache-dir",
        "--use-feature",
        "--use-deprecated",
        "--keyring-provider",
    }
)

# pip install patterns for version-warning extraction
_CHAIN_SPLIT_RE = re.compile(r"\s*&&\s*|\s*\|\|\s*|\s*;\s*")
_PIP_INSTALL_ARG_RE = re.compile(
    r'(?i)^(?:"?(?:pip3?(?:\.\d+)?|(?:python3?(?:\.\d+)?|py)(?:\.exe)?)"?\s+'
    r"(?:(?:-m\s+)?pip\s+)?install|uv\s+pip\s+install)\s+(.*)$",
)


def get_runtime_venv_dir() -> Path:
    override = (os.environ.get("JIUWENCLAW_RUNTIME_VENV") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return get_user_workspace_dir() / _DEFAULT_VENV_DIRNAME


def _venv_scripts_dir(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts"
    return venv_dir / "bin"


def get_runtime_python(*, ensure: bool = True) -> Path:
    venv_dir = ensure_runtime_venv() if ensure else get_runtime_venv_dir()
    scripts = _venv_scripts_dir(venv_dir)
    name = "python.exe" if os.name == "nt" else "python"
    return scripts / name


def _posix_venv_site_packages_path(venv_dir: Path, python_version: str) -> Path:
    return venv_dir / "lib" / f"python{python_version}" / "site-packages"


def _venv_site_packages_path(
    venv_dir: Path, python_version: str | None = None
) -> Path:
    if os.name == "nt":
        return venv_dir / "Lib" / "site-packages"
    version = (python_version or "").strip()
    if not re.fullmatch(r"\d+\.\d+", version):
        version = f"{sys.version_info.major}.{sys.version_info.minor}"
    return _posix_venv_site_packages_path(venv_dir, version)


def _venv_site_packages(venv_dir: Path) -> Path | None:
    lib_root = _venv_site_packages_path(venv_dir)
    return lib_root if lib_root.is_dir() else None


def _is_python_executable(path: Path) -> bool:
    return path.name.lower() in {"python", "python.exe", "python3", "python3.exe"}


def _bundled_python_relative() -> Path:
    if os.name == "nt":
        return Path("tools") / "python" / "python.exe"
    return Path("tools") / "python" / "bin" / "python3"


def _install_roots() -> list[Path]:
    roots: list[Path] = []
    try:
        exe = Path(sys.executable).resolve()
        roots.append(exe.parent)
        if exe.parent.name.lower() in {"scripts", "bin"}:
            roots.append(exe.parent.parent)
    except OSError:
        pass

    seen: set[str] = set()
    unique: list[Path] = []
    for root in roots:
        key = os.path.normcase(str(root))
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def _discover_bundled_python() -> Path | None:
    rel = _bundled_python_relative()
    for root in _install_roots():
        candidate = (root / rel).resolve()
        if candidate.is_file():
            return candidate
    return None


def _discover_system_python() -> Path | None:
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            return Path(found).resolve()
    if os.name != "nt":
        return None
    py_launcher = shutil.which("py")
    if not py_launcher:
        return None
    try:
        result = subprocess.run(
            [py_launcher, "-3", "-c", "import sys; print(sys.executable)"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return None
    line = (result.stdout or "").strip()
    if not line:
        return None
    candidate = Path(line).resolve()
    return candidate if candidate.is_file() else None


def _read_pyvenv_cfg(venv_dir: Path) -> dict[str, str]:
    cfg = venv_dir / "pyvenv.cfg"
    try:
        lines = cfg.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    values: dict[str, str] = {}
    for line in lines:
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip().lower()] = value.strip()
    return values


def _venv_cfg_for_interpreter(candidate: Path) -> Path | None:
    parent = candidate.parent
    if parent.name.lower() not in {"scripts", "bin"}:
        return None
    cfg = parent.parent / "pyvenv.cfg"
    return cfg if cfg.is_file() else None


def _interpreter_from_home(home: Path) -> Path | None:
    if os.name == "nt":
        names = [f"python{sys.version_info.major}.{sys.version_info.minor}.exe", "python3.exe", "python.exe"]
        dirs = [home, home / "Scripts"]
    else:
        names = [
            f"python{sys.version_info.major}.{sys.version_info.minor}",
            "python3",
            "python",
        ]
        dirs = [home, home / "bin"]
    for directory in dirs:
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return None


def _unwrap_venv_python(candidate: Path) -> Path:
    """Resolve a venv launcher to the real base interpreter it runs on.

    On Windows, copying a venv's ``Scripts/python.exe`` into another venv and
    pointing ``pyvenv.cfg`` at the parent's ``Scripts`` makes the launcher
    resolve back to the parent environment.  Follow ``pyvenv.cfg`` ``home``
    entries until a non-venv interpreter is reached.
    """
    current = candidate
    seen: set[str] = set()
    for _ in range(5):
        key = _normalized_path_key(str(current))
        if key in seen:
            break
        seen.add(key)
        cfg = _venv_cfg_for_interpreter(current)
        if cfg is None:
            return current
        home = _read_pyvenv_cfg(cfg.parent).get("home")
        if not home:
            return current
        resolved = _interpreter_from_home(Path(home))
        if resolved is None:
            return current
        current = resolved
    return current


def resolve_base_python() -> Path:
    """Real (non-venv) interpreter used as the base for isolation_venv creation."""
    override = (os.environ.get("JIUWENCLAW_BASE_PYTHON") or "").strip()
    if override:
        candidate = Path(override).expanduser().resolve()
        if candidate.is_file():
            return _unwrap_venv_python(candidate)
        raise RuntimeError(f"JIUWENCLAW_BASE_PYTHON does not exist: {candidate}")

    executable = Path(sys.executable).resolve()
    if _is_python_executable(executable) and executable.is_file():
        return _unwrap_venv_python(executable)

    bundled = _discover_bundled_python()
    if bundled is not None:
        return _unwrap_venv_python(bundled)

    system_python = _discover_system_python()
    if system_python is not None:
        return _unwrap_venv_python(system_python)

    raise RuntimeError(
        "Cannot resolve base Python for isolation_venv. Set JIUWENCLAW_BASE_PYTHON "
        "or install Python on PATH."
    )


def _site_packages_candidates_for_dir(base_dir: Path, *, include_parent: bool) -> list[Path]:
    if os.name == "nt":
        candidates = [base_dir / "Lib" / "site-packages"]
        if include_parent:
            candidates.append(base_dir.parent / "Lib" / "site-packages")
        return candidates
    py_ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    candidates = [base_dir / "lib" / py_ver / "site-packages"]
    if include_parent:
        candidates.append(base_dir.parent / "lib" / py_ver / "site-packages")
    candidates.append(base_dir / "Lib" / "site-packages")
    return candidates


def _base_python_site_packages(base_python: Path) -> Path | None:
    base_dir = base_python.parent
    candidates = _site_packages_candidates_for_dir(
        base_dir, include_parent=base_dir.name.lower() in {"scripts", "bin"}
    )
    cfg = _venv_cfg_for_interpreter(base_python)
    if cfg is not None:
        home = _read_pyvenv_cfg(cfg.parent).get("home")
        if home:
            candidates.extend(
                _site_packages_candidates_for_dir(Path(home), include_parent=False)
            )
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def _seed_pip_into_venv(base_python: Path, site_packages: Path) -> None:
    """Copy the base interpreter's pip package into the venv (offline-capable)."""
    if (site_packages / "pip").is_dir():
        return
    base_site = _base_python_site_packages(base_python)
    if base_site is None:
        logger.warning(
            "[pip_env] base site-packages not found under %s; isolation venv may lack pip",
            base_python.parent,
        )
        return
    copied = False
    for pattern in ("pip-*.dist-info", "pip"):
        for src in sorted(base_site.glob(pattern)):
            dst = site_packages / src.name
            if dst.exists():
                continue
            try:
                if src.is_dir():
                    shutil.copytree(src, dst)
                else:
                    shutil.copy2(src, dst)
                copied = True
            except OSError as exc:
                logger.warning("[pip_env] failed to seed %s into isolation venv: %s", src, exc)
    if not copied:
        logger.warning(
            "[pip_env] pip not found in base site-packages %s; isolation venv may lack pip",
            base_site,
        )


def _create_runtime_venv_without_virtualenv(venv_dir: Path) -> None:
    """Create a minimal venv without the third-party virtualenv package.

    Works on Windows embeddable Python: copies the base interpreter (and its
    runtime DLLs), writes pyvenv.cfg, and copies the base pip package so the
    venv is usable offline and never writes to the bundled interpreter.
    """
    base_python = resolve_base_python()
    base_dir = base_python.parent
    scripts = _venv_scripts_dir(venv_dir)
    site_packages = _venv_site_packages_path(venv_dir)
    scripts.mkdir(parents=True, exist_ok=True)
    site_packages.mkdir(parents=True, exist_ok=True)

    target_exe = scripts / ("python.exe" if os.name == "nt" else "python")
    if not target_exe.exists():
        if os.name == "nt":
            shutil.copy2(base_python, target_exe)
            for pattern in ("python3*.dll", "vcruntime*.dll"):
                for dll in sorted(base_dir.glob(pattern)):
                    dst = scripts / dll.name
                    if not dst.exists():
                        shutil.copy2(dll, dst)
        else:
            try:
                target_exe.symlink_to(base_python)
            except OSError:
                shutil.copy2(base_python, target_exe)

    if os.name != "nt":
        python3 = scripts / "python3"
        if not python3.exists():
            try:
                python3.symlink_to(base_python)
            except OSError:
                shutil.copy2(base_python, python3)

    version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    pyvenv_cfg = venv_dir / "pyvenv.cfg"
    pyvenv_cfg.write_text(
        "\n".join(
            [
                f"home = {base_dir}",
                "include-system-site-packages = false",
                f"version = {version}",
                f"executable = {base_python}",
                f"command = {base_python} -m venv {venv_dir}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    _seed_pip_into_venv(base_python, site_packages)


def _create_runtime_venv_dir(venv_dir: Path) -> None:
    """Create isolation_venv using the built-in builder.

    The built-in builder is deterministic and offline-capable; it avoids
    importing ``virtualenv`` in-process, where import hooks (e.g.
    ``beartype.claw``) break ``distlib`` resource loading.
    """
    base_python = resolve_base_python()
    logger.info(
        "[pip_env] Creating isolation venv at %s (built-in, python=%s)",
        venv_dir,
        base_python,
    )
    try:
        _create_runtime_venv_without_virtualenv(venv_dir)
    except OSError as exc:
        raise subprocess.CalledProcessError(1, "venv-builder", str(venv_dir)) from exc

    pyvenv_cfg = venv_dir / "pyvenv.cfg"
    if not pyvenv_cfg.is_file():
        raise subprocess.CalledProcessError(1, "isolation-venv", str(venv_dir))


def _validate_runtime_venv(runtime_py: Path, venv_dir: Path) -> None:
    """Verify the runtime interpreter really installs into *venv_dir*.

    A nested Windows venv launcher can report ``--version`` from the isolation
    path while ``sys.prefix`` and its install directory still point at the
    parent environment.  Refuse to allow pip mutations unless both ``prefix``
    and ``purelib`` resolve to this isolation venv.
    """
    if not runtime_py.is_file():
        raise RuntimeError(
            f"isolation_venv validation failed: runtime python missing: {runtime_py}"
        )
    script = (
        "import json, sys, sysconfig; "
        "print('JIUWENCLAW_VENV_CHECK:' + json.dumps({"
        "'prefix': sys.prefix, "
        "'base_prefix': sys.base_prefix, "
        "'purelib': sysconfig.get_paths().get('purelib', ''), "
        "'version': f'{sys.version_info.major}.{sys.version_info.minor}', "
        "'executable': sys.executable}))"
    )
    try:
        result = subprocess.run(
            [str(runtime_py), "-c", script],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(
            f"isolation_venv validation failed: cannot query runtime python {runtime_py}: {exc}"
        ) from exc

    payload: dict[str, str] | None = None
    for line in (result.stdout or "").splitlines():
        if line.startswith("JIUWENCLAW_VENV_CHECK:"):
            try:
                payload = json.loads(line.split(":", 1)[1])
            except (ValueError, TypeError):
                payload = None
            break
    if not isinstance(payload, dict):
        raise RuntimeError(
            f"isolation_venv validation failed: unexpected runtime probe output from {runtime_py}"
        )

    expected_root = _normalized_path_key(str(venv_dir.resolve()))
    probe_version = str(payload.get("version") or "")
    expected_site_path = _venv_site_packages_path(venv_dir, probe_version)
    expected_site = _normalized_path_key(str(expected_site_path.resolve()))
    prefix = str(payload.get("prefix") or "")
    purelib = str(payload.get("purelib") or "")
    actual_prefix = _normalized_path_key(str(Path(prefix).resolve())) if prefix else ""
    actual_site = _normalized_path_key(str(Path(purelib).resolve())) if purelib else ""
    if actual_prefix != expected_root or actual_site != expected_site:
        raise RuntimeError(
            "isolation_venv validation failed: runtime python resolved to "
            f"prefix={prefix or '<empty>'} purelib={purelib or '<empty>'}; "
            f"expected prefix={venv_dir} purelib={expected_site_path}"
        )


def _ensure_runtime_pip(runtime_py: Path) -> None:
    """Require pip to be usable inside the isolation venv."""
    try:
        subprocess.run(
            [str(runtime_py), "-m", "pip", "--version"],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(
            f"isolation_venv validation failed: pip unavailable in runtime python {runtime_py}: {exc}"
        ) from exc


def _validate_and_prepare_runtime_venv(runtime_py: Path, venv_dir: Path) -> None:
    _validate_runtime_venv(runtime_py, venv_dir)
    _ensure_runtime_pip(runtime_py)


def _venv_validation_stamp(venv_dir: Path) -> tuple[int, int, int, int] | None:
    pyvenv_cfg = venv_dir / "pyvenv.cfg"
    runtime_py = _venv_scripts_dir(venv_dir) / (
        "python.exe" if os.name == "nt" else "python"
    )
    try:
        cfg_stat = pyvenv_cfg.stat()
        py_stat = runtime_py.stat()
    except OSError:
        return None
    return (
        cfg_stat.st_mtime_ns,
        cfg_stat.st_size,
        py_stat.st_mtime_ns,
        py_stat.st_size,
    )


def _runtime_venv_is_validated(venv_dir: Path) -> bool:
    if _venv_ready != venv_dir:
        return False
    stamp = _venv_validation_stamp(venv_dir)
    return stamp is not None and _venv_ready_stamp == stamp


def ensure_runtime_venv() -> Path:
    global _venv_ready, _venv_ready_stamp
    venv_dir = get_runtime_venv_dir()
    if _runtime_venv_is_validated(venv_dir):
        return venv_dir

    with _venv_lock:
        if _runtime_venv_is_validated(venv_dir):
            return venv_dir

        venv_dir.parent.mkdir(parents=True, exist_ok=True)
        pyvenv_cfg = venv_dir / "pyvenv.cfg"
        if not pyvenv_cfg.is_file():
            _create_runtime_venv_dir(venv_dir)

        runtime_py = get_runtime_python(ensure=False)
        _validate_and_prepare_runtime_venv(runtime_py, venv_dir)

        _venv_ready = venv_dir
        _venv_ready_stamp = _venv_validation_stamp(venv_dir)
        return venv_dir


def get_runtime_pip_argv(*extra: str) -> list[str]:
    runtime_py = get_runtime_python()
    return [str(runtime_py), "-m", "pip", *extra]


def ensure_runtime_import_path() -> None:
    global _import_path_ready
    if _import_path_ready:
        return
    venv_dir = ensure_runtime_venv()
    site = _venv_site_packages(venv_dir)
    if site is None:
        return
    site_str = str(site.resolve())
    if site_str not in sys.path:
        sys.path.append(site_str)
    _import_path_ready = True


def _find_env_key(env: dict[str, str], name: str) -> str | None:
    upper = name.upper()
    for key in env:
        if key.upper() == upper:
            return key
    return None


def _prepend_env_path(env: dict[str, str], name: str, entry: str) -> None:
    key = _find_env_key(env, name) or name
    existing = env.get(key, "")
    parts = [part for part in existing.split(os.pathsep) if part]
    normalized_entry = os.path.normcase(os.path.normpath(entry))
    if any(os.path.normcase(os.path.normpath(part)) == normalized_entry for part in parts):
        return
    env[key] = os.pathsep.join([entry, existing]) if existing else entry


def runtime_subprocess_env(
    base: dict[str, str] | None = None,
    *,
    ensure: bool = True,
) -> dict[str, str]:
    env = dict(base if base is not None else os.environ)
    venv_dir = ensure_runtime_venv() if ensure else get_runtime_venv_dir()
    scripts = _venv_scripts_dir(venv_dir)
    env[_find_env_key(env, "VIRTUAL_ENV") or "VIRTUAL_ENV"] = str(venv_dir)
    _prepend_env_path(env, "PATH", str(scripts))

    site = _venv_site_packages(venv_dir)
    if site is not None:
        _prepend_env_path(env, "PYTHONPATH", str(site.resolve()))

    env[_find_env_key(env, "PIP_REQUIRE_VIRTUALENV") or "PIP_REQUIRE_VIRTUALENV"] = "1"
    return env


def runtime_env_delta(*, ensure: bool = True) -> dict[str, str]:
    """Minimal env overrides for tool inputs that run isolated pip commands.

    Only isolation markers are returned; host environment values are merged at
    the subprocess spawn layer so they never leak into tool-call logs.
    """
    venv_dir = ensure_runtime_venv() if ensure else get_runtime_venv_dir()
    return {
        "VIRTUAL_ENV": str(venv_dir),
        "PIP_REQUIRE_VIRTUALENV": "1",
    }


def _quote_for_shell(path: Path) -> str:
    text = str(path)
    if os.name == "nt":
        # Always quote on Windows: cmd.exe misparses unquoted paths (e.g. .office-claw).
        return f'"{text}"'
    return shlex.quote(text)


def _normalize_shell_hint(shell: str | None) -> str | None:
    if not shell:
        return None
    lowered = shell.strip().lower()
    if lowered in {"powershell", "pwsh", "ps"}:
        return "powershell"
    if lowered in {"cmd", "cmd.exe"}:
        return "cmd"
    if lowered in {"bash", "sh", "gitbash", "zsh"}:
        return "bash"
    return None


def _normalized_path_key(path_str: str) -> str:
    return os.path.normcase(os.path.normpath(path_str))


def _bundled_python_dirs_uncached(executable: str, override: str) -> tuple[Path, ...]:
    candidates: list[Path] = []
    if executable:
        candidates.append(Path(executable))
    bundled = _discover_bundled_python()
    if bundled is not None:
        candidates.append(bundled)
    if override:
        try:
            candidates.append(Path(override).expanduser().resolve())
        except OSError:
            pass

    dirs: list[Path] = []
    seen: set[str] = set()
    sub = "Scripts" if os.name == "nt" else "bin"
    for exe in candidates:
        parent = exe.parent
        roots = [parent, parent / sub]
        if parent.name.lower() in {"scripts", "bin"}:
            roots.extend([parent.parent, parent.parent / sub])
        for root in roots:
            key = _normalized_path_key(str(root))
            if key not in seen:
                seen.add(key)
                dirs.append(root)
    return tuple(dirs)


@functools.lru_cache(maxsize=16)
def _bundled_python_dirs_cached(executable: str, override: str) -> tuple[Path, ...]:
    return _bundled_python_dirs_uncached(executable, override)


def _bundled_python_dirs() -> list[Path]:
    """Directories whose python/pip executables belong to the bundled runtime."""
    try:
        executable = str(Path(sys.executable).resolve())
    except OSError:
        executable = ""
    override = (os.environ.get("JIUWENCLAW_BASE_PYTHON") or "").strip()
    return list(_bundled_python_dirs_cached(executable, override))


def _exe_name(value: str) -> str:
    return Path(value.replace("\\", "/")).name.lower()


def _command_name(value: str) -> str:
    return _exe_name(value).removesuffix(".exe")


def _classify_executable(value: str) -> tuple[str, str] | None:
    """Classify an executable token into (kind, target).

    kind is one of ``python``, ``py``, ``pip``, ``uv``.  target is one of
    ``bare``, ``bundled``, ``runtime``.  Returns None for anything else
    (including interpreters inside unrelated virtual environments).
    """
    raw = (value or "").strip()
    if not raw:
        return None
    name = _exe_name(raw)
    has_sep = "/" in raw or "\\" in raw
    if not has_sep:
        if _PYTHON_EXE_RE.match(name):
            return ("python", "bare")
        if name in {"py", "py.exe"}:
            return ("py", "bare")
        if name in {"uv", "uv.exe"}:
            return ("uv", "bare")
        if _PIP_EXE_RE.match(name):
            return ("pip", "bare")
        return None

    norm = _normalized_path_key(raw)
    runtime_scripts = _normalized_path_key(str(_venv_scripts_dir(get_runtime_venv_dir())))
    if os.path.normcase(os.path.dirname(norm)) == runtime_scripts:
        if _PYTHON_EXE_RE.match(name):
            return ("python", "runtime")
        if _PIP_EXE_RE.match(name):
            return ("pip", "runtime")
        return None

    for root in _bundled_python_dirs():
        root_key = _normalized_path_key(str(root))
        try:
            common = os.path.commonpath([norm, root_key])
        except ValueError:
            continue
        if os.path.normcase(common) != os.path.normcase(root_key):
            continue
        if _PYTHON_EXE_RE.match(name):
            return ("python", "bundled")
        if _PIP_EXE_RE.match(name):
            return ("pip", "bundled")
        if name in {"py", "py.exe"}:
            return ("py", "bundled")
        if name in {"uv", "uv.exe"}:
            return ("uv", "bundled")
        return None
    return None


@dataclass
class _ShellWord:
    start: int
    end: int
    raw: str
    value: str
    quoted: bool


@dataclass
class _ShellWrapper:
    prefix: str
    suffix: str
    payload: str
    quote: str | None
    inner_shell: str | None


@dataclass
class _ChunkPlan:
    text: str
    separator: str
    words: list[_ShellWord]
    head_index: int
    head: _ShellWord
    had_call_operator: bool
    kind: str
    target: str
    verb: str | None = None
    pip_module: bool = False
    pip_verb: str | None = None
    wrapper: _ShellWrapper | None = None
    wrapper_mutates: bool = False
    wrapper_needs_venv: bool = False


_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _tokenize_shell_chunk(chunk: str) -> list[_ShellWord]:
    words: list[_ShellWord] = []
    i = 0
    n = len(chunk)
    while i < n:
        while i < n and chunk[i].isspace():
            i += 1
        if i >= n:
            break
        start = i
        value_chars: list[str] = []
        quoted = False
        while i < n and not chunk[i].isspace():
            ch = chunk[i]
            if ch == '"':
                quoted = True
                i += 1
                while i < n and chunk[i] != '"':
                    if chunk[i] == "\\" and i + 1 < n and chunk[i + 1] in '"\\$`':
                        value_chars.append(chunk[i + 1])
                        i += 2
                    else:
                        value_chars.append(chunk[i])
                        i += 1
                if i < n and chunk[i] == '"':
                    i += 1
            elif ch == "'":
                quoted = True
                i += 1
                while i < n and chunk[i] != "'":
                    value_chars.append(chunk[i])
                    i += 1
                if i < n and chunk[i] == "'":
                    i += 1
            elif ch == "\\" and os.name != "nt" and i + 1 < n:
                value_chars.append(chunk[i + 1])
                i += 2
            else:
                value_chars.append(ch)
                i += 1
        words.append(
            _ShellWord(
                start=start,
                end=i,
                raw=chunk[start:i],
                value="".join(value_chars),
                quoted=quoted,
            )
        )
    return words


def _parse_heredoc_marker(command: str, index: int) -> tuple[str, bool, int] | None:
    """Parse a ``<<DELIM`` marker at *index*; return (delim, strip_tabs, end)."""
    n = len(command)
    j = index + 2
    if j < n and command[j] == "<":
        return None
    strip_tabs = False
    if j < n and command[j] == "-":
        strip_tabs = True
        j += 1
    while j < n and command[j] in " \t":
        j += 1
    if j >= n:
        return None
    if command[j] in {"'", '"'}:
        quote_char = command[j]
        j += 1
        delim_start = j
        while j < n and command[j] != quote_char:
            j += 1
        delimiter = command[delim_start:j]
        if j < n:
            j += 1
    else:
        delim_start = j
        while j < n and not command[j].isspace() and command[j] not in ";&|<>()":
            j += 1
        delimiter = command[delim_start:j]
        if j < n and command[j] in "()":
            # A word ending at an unquoted paren is an arithmetic operand
            # (``((a << 2))``), never a heredoc delimiter.
            return None
    if not delimiter:
        return None
    return delimiter, strip_tabs, j


def _find_heredoc_body_end(
    command: str, body_start: int, marker: tuple[str, bool]
) -> int:
    delimiter, strip_tabs = marker
    n = len(command)
    pos = body_start
    while pos <= n:
        line_end = command.find("\n", pos)
        if line_end == -1:
            line_end = n
        line = command[pos:line_end]
        if line.endswith("\r"):
            line = line[:-1]
        candidate = line.lstrip("\t") if strip_tabs else line
        if candidate == delimiter:
            return line_end + 1 if line_end < n else n
        if line_end >= n:
            return n
        pos = line_end + 1
    return n


def _skip_arithmetic_expansion(command: str, start: int, depth: int = 2) -> int:
    """Return the index after a ``$((...))``/``((...))`` expression body.

    ``<<`` inside arithmetic is a left-shift, not a heredoc marker.
    """
    n = len(command)
    i = start
    while i < n and depth > 0:
        ch = command[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        i += 1
    return i


def _at_shell_command_start(command: str, index: int) -> bool:
    j = index - 1
    while j >= 0 and command[j] in " \t":
        j -= 1
    if j < 0:
        return True
    return command[j] in ";|&\n\r(){}"


_ARITHMETIC_CONTEXT_KEYWORDS = frozenset(
    {"if", "while", "until", "elif", "for", "else", "do", "then"}
)


def _after_arithmetic_keyword(command: str, index: int) -> bool:
    """Return True when the ``((`` at *index* follows a control keyword.

    ``if ((1 << 2)); ...`` / ``for ((i = 1 << 2; ...))`` open an arithmetic
    command even though ``((`` is not at a shell command boundary; the ``<<``
    inside is a left shift, not a heredoc marker. ``!`` (negation) and
    ``then`` (statement position) reach the same arithmetic-command slot.
    """
    j = index - 1
    while j >= 0 and command[j] in " \t\n\r":
        j -= 1
    if j < 0:
        return False
    if command[j] == "!":
        return True
    end = j + 1
    while j >= 0 and (command[j].isalnum() or command[j] == "_"):
        j -= 1
    word_start = j + 1
    return command[word_start:end] in _ARITHMETIC_CONTEXT_KEYWORDS


def _split_shell_chunks(command: str) -> list[tuple[str, str]]:
    chunks: list[tuple[str, str]] = []
    start = 0
    i = 0
    n = len(command)
    quote: str | None = None
    pending_heredocs: list[tuple[str, bool]] = []
    while i < n:
        ch = command[i]
        if quote:
            if quote == '"':
                if ch == "\\" and i + 1 < n:
                    i += 2
                    continue
                if ch == '"':
                    quote = None
            elif ch == "'":
                quote = None
            i += 1
            continue
        if ch in {'"', "'"}:
            quote = ch
            i += 1
            continue
        if ch == "\\" and os.name != "nt" and i + 1 < n:
            i += 2
            continue
        if command.startswith("$((", i):
            i = _skip_arithmetic_expansion(command, i + 3, 2)
            continue
        if command.startswith("((", i) and (
            _at_shell_command_start(command, i)
            or _after_arithmetic_keyword(command, i)
        ):
            i = _skip_arithmetic_expansion(command, i + 2, 2)
            continue
        if command.startswith("<<<", i):
            # Here-string operator: consume it whole. Advancing a single
            # ``<`` leaves the trailing two for the next scan round, where
            # they are mistaken for a heredoc marker whose body swallows
            # the following lines -- a chained ``pip install`` after
            # ``read x <<< data`` would never be seen.
            i += 3
            continue
        if command.startswith("<<", i):
            marker = _parse_heredoc_marker(command, i)
            if marker is not None:
                delimiter, strip_tabs, marker_end = marker
                pending_heredocs.append((delimiter, strip_tabs))
                i = marker_end
                continue
        sep = ""
        if command.startswith("&&", i):
            sep = "&&"
        elif command.startswith("||", i):
            sep = "||"
        elif ch in ";\n":
            sep = ch
        elif ch == "|":
            sep = "|"
        if sep:
            if sep == "\n" and pending_heredocs:
                body_end = i + 1
                for marker in pending_heredocs:
                    body_end = _find_heredoc_body_end(command, body_end, marker)
                    if body_end >= n:
                        break
                chunks.append((command[start:body_end], ""))
                pending_heredocs.clear()
                i = body_end
                start = body_end
                continue
            chunks.append((command[start:i], sep))
            i += len(sep)
            start = i
            continue
        i += 1
    chunks.append((command[start:], ""))
    return chunks


def _command_head_tokens(words: list[_ShellWord]) -> tuple[int, _ShellWord, bool] | None:
    index = 0
    had_call = False
    while index < len(words):
        word = words[index]
        if word.value == "&":
            had_call = True
            index += 1
            continue
        if word.value in {".", "@"}:
            index += 1
            continue
        if word.value.lower() == "call":
            index += 1
            continue
        if _ENV_ASSIGN_RE.match(word.value):
            index += 1
            continue
        return index, word, had_call
    return None


_BASH_VALUE_OPTIONS = frozenset({"-o", "+o", "--rcfile", "--init-file"})
_POWERSHELL_VALUE_OPTIONS = frozenset(
    {
        "-executionpolicy",
        "-ep",
        "-windowstyle",
        "-w",
        "-configurationname",
        "-config",
        "-outputformat",
        "-of",
        "-inputformat",
        "-if",
        "-workingdirectory",
        "-wd",
        "-settingsfile",
        "-custompipename",
        "-version",
        "-v",
    }
)
_LAUNCHER_VALUE_OPTIONS: dict[str, frozenset[str]] = {
    "env": frozenset({"-u", "--unset", "-c", "--chdir", "-s", "--split-string", "--argv0"}),
    "doas": frozenset({"-u", "-c"}),
    "sudo": frozenset(
        {
            "-u",
            "-g",
            "-c",
            "-d",
            "-h",
            "-p",
            "-r",
            "-t",
            "--user",
            "--group",
            "--close-from",
            "--chdir",
            "--host",
            "--prompt",
            "--role",
            "--type",
            "--other-user",
            "--chroot",
            "--auth-type",
            "--command-timeout",
        }
    ),
    "exec": frozenset({"-a"}),
    "time": frozenset({"-o", "--output", "-f", "--format"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "nohup": frozenset(),
    "command": frozenset(),
}


def _pip_command_verb(words: list[_ShellWord], start: int) -> str | None:
    i = start
    while i < len(words):
        val = words[i].value
        if val == "--":
            i += 1
            break
        if val.startswith("-"):
            name = val.split("=", 1)[0].lower()
            if (
                "=" not in val
                and name in _PIP_GLOBAL_VALUE_OPTIONS
                and i + 1 < len(words)
            ):
                i += 2
            else:
                i += 1
            continue
        return val.lower()
    if i < len(words):
        return words[i].value.lower()
    return None


def _python_m_pip_state(
    words: list[_ShellWord],
    head_index: int,
    *,
    is_py_launcher: bool,
) -> tuple[bool, str | None]:
    i = head_index + 1
    if is_py_launcher:
        while i < len(words) and _PY_LAUNCHER_VERSION_FLAG_RE.match(words[i].value):
            i += 1
    while i < len(words):
        tok = words[i].value
        if tok == "-m":
            if i + 1 < len(words) and words[i + 1].value.lower() in {"pip", "pip.exe"}:
                return True, _pip_command_verb(words, i + 2)
            return False, None
        if tok in {"-c", "-"}:
            return False, None
        if tok in {"-X", "-W"} and i + 1 < len(words):
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return False, None
    return False, None


def _wrapper_from_tokens(
    text: str,
    words: list[_ShellWord],
    first_idx: int,
    end_idx: int,
    *,
    inner_shell: str | None,
) -> _ShellWrapper | None:
    if first_idx >= end_idx or first_idx >= len(words):
        return None
    end_idx = min(end_idx, len(words))
    first = words[first_idx]
    last = words[end_idx - 1]
    prefix = text[: first.start]
    suffix = text[last.end:]
    if end_idx == first_idx + 1:
        raw = first.raw
        if len(raw) >= 2 and raw[0] in {"'", '"'} and raw[-1] == raw[0]:
            return _ShellWrapper(prefix, suffix, first.value, raw[0], inner_shell)
    return _ShellWrapper(
        prefix, suffix, text[first.start:last.end], None, inner_shell
    )


def _extract_shell_wrapper(
    text: str, words: list[_ShellWord], head_index: int
) -> _ShellWrapper | None:
    name = _command_name(words[head_index].value)
    idx = head_index + 1

    if name == "cmd":
        while idx < len(words):
            if words[idx].value.lower() in {"/c", "/k"}:
                return _wrapper_from_tokens(
                    text, words, idx + 1, len(words), inner_shell="cmd"
                )
            idx += 1
        return None

    if name in {"bash", "sh", "zsh", "dash", "ksh", "gitbash"}:
        while idx < len(words):
            val = words[idx].value
            low = val.lower()
            if low == "--":
                return None
            if low in _BASH_VALUE_OPTIONS:
                idx += 2
                continue
            if low.startswith("-") and not low.startswith("--"):
                if "c" in low[1:]:
                    return _wrapper_from_tokens(
                        text, words, idx + 1, idx + 2, inner_shell="bash"
                    )
                idx += 1
                continue
            if low.startswith("--"):
                idx += 1
                continue
            return None
        return None

    if name in {"powershell", "pwsh"}:
        while idx < len(words):
            val = words[idx].value
            low = val.lower()
            opt = low.split(":", 1)[0]
            if opt in {"-command", "-c"}:
                return _wrapper_from_tokens(
                    text, words, idx + 1, len(words), inner_shell="powershell"
                )
            if opt in {"-encodedcommand", "-enc", "-e", "-ec", "-file", "-f"}:
                return None
            if opt.startswith("-"):
                if (
                    opt in _POWERSHELL_VALUE_OPTIONS
                    and ":" not in low
                    and idx + 1 < len(words)
                ):
                    idx += 2
                else:
                    idx += 1
                continue
            return _wrapper_from_tokens(
                text, words, idx, len(words), inner_shell="powershell"
            )
        return None

    value_opts = _LAUNCHER_VALUE_OPTIONS.get(name)
    if value_opts is not None:
        while idx < len(words):
            val = words[idx].value
            low = val.lower()
            if low == "--":
                idx += 1
                break
            if low.startswith("-"):
                opt = low.split("=", 1)[0]
                if opt in value_opts and "=" not in low and idx + 1 < len(words):
                    idx += 2
                else:
                    idx += 1
                continue
            if _ENV_ASSIGN_RE.match(val):
                idx += 1
                continue
            break
        if idx >= len(words):
            return None
        return _wrapper_from_tokens(
            text, words, idx, len(words), inner_shell=None
        )
    return None


_PROJECT_ENV_ACTIVATION_NAMES = frozenset(
    {
        "activate",
        "activate.bat",
        "activate.cmd",
        "activate.ps1",
        "activate.sh",
        "activate.fish",
        "activate.csh",
        "activate.nu",
    }
)
_PROJECT_ENV_ASSIGNMENT_NAMES = frozenset({"VIRTUAL_ENV", "CONDA_PREFIX"})


def _word_selects_project_env(value: str, raw: str | None = None) -> bool:
    candidates = [value or ""]
    if raw is not None and raw != value:
        candidates.append(raw)
    for candidate in candidates:
        text = candidate.strip().strip("'\"")
        if not text:
            continue
        if _ENV_ASSIGN_RE.match(text):
            name, _, env_value = text.partition("=")
            if (
                name.upper() in _PROJECT_ENV_ASSIGNMENT_NAMES
                and bool(env_value.strip())
            ):
                return True
            continue
        if _exe_name(text) in _PROJECT_ENV_ACTIVATION_NAMES:
            return True
    return False


def command_selects_project_env(command: str, *, depth: int = 0) -> bool:
    """Return True when *command* activates or explicitly selects an env.

    Used to keep non-mutating ``python`` invocations on the caller's chosen
    project environment (for example ``call activate.bat && python ...``)
    instead of redirecting them to the isolation venv.
    """
    if not (command or "").strip():
        return False
    for chunk_text, _sep in _split_shell_chunks(command):
        words = _tokenize_shell_chunk(chunk_text)
        if not words:
            continue
        if any(
            _word_selects_project_env(word.value, word.raw) for word in words
        ):
            return True
        head_info = _command_head_tokens(words)
        if head_info is None or depth >= _MAX_WRAPPER_DEPTH:
            continue
        head_index, head, _had_call = head_info
        if _classify_executable(head.value) is not None:
            continue
        wrapper = _extract_shell_wrapper(chunk_text, words, head_index)
        if wrapper is not None and command_selects_project_env(
            wrapper.payload, depth=depth + 1
        ):
            return True
    return False


def command_invokes_runtime(command: str, *, depth: int = 0) -> bool:
    """Return True when any command segment invokes the isolation runtime."""
    if not (command or "").strip():
        return False
    for chunk_text, sep in _split_shell_chunks(command):
        plan = _analyze_chunk(chunk_text, sep, depth=depth)
        if plan is None:
            continue
        if plan.wrapper is not None:
            if depth >= _MAX_WRAPPER_DEPTH:
                continue
            if command_invokes_runtime(plan.wrapper.payload, depth=depth + 1):
                return True
            continue
        if plan.target == "runtime":
            return True
    return False


def _analyze_chunk(
    text: str,
    separator: str,
    *,
    depth: int = 0,
) -> _ChunkPlan | None:
    words = _tokenize_shell_chunk(text)
    if not words:
        return None
    head_info = _command_head_tokens(words)
    if head_info is None:
        return None
    head_index, head, had_call = head_info
    classified = _classify_executable(head.value)
    if classified is None:
        if depth >= _MAX_WRAPPER_DEPTH:
            return None
        wrapper = _extract_shell_wrapper(text, words, head_index)
        if wrapper is None:
            return None
        inner_plans = [
            _analyze_chunk(chunk_text, sep, depth=depth + 1)
            for chunk_text, sep in _split_shell_chunks(wrapper.payload)
        ]
        if not any(inner_plan is not None for inner_plan in inner_plans):
            return None
        return _ChunkPlan(
            text=text,
            separator=separator,
            words=words,
            head_index=head_index,
            head=head,
            had_call_operator=had_call,
            kind="wrapper",
            target="wrapper",
            wrapper=wrapper,
            wrapper_mutates=any(
                inner_plan is not None and _plan_is_mutation(inner_plan)
                for inner_plan in inner_plans
            ),
            wrapper_needs_venv=any(
                inner_plan is not None and _plan_needs_venv_creation(inner_plan)
                for inner_plan in inner_plans
            ),
        )
    kind, target = classified
    plan = _ChunkPlan(
        text=text,
        separator=separator,
        words=words,
        head_index=head_index,
        head=head,
        had_call_operator=had_call,
        kind=kind,
        target=target,
    )
    if kind in {"python", "py"}:
        is_pip, verb = _python_m_pip_state(words, head_index, is_py_launcher=(kind == "py"))
        plan.pip_module = is_pip
        plan.pip_verb = verb
        plan.verb = verb
    elif kind == "pip":
        plan.verb = _pip_command_verb(words, head_index + 1)
    elif kind == "uv":
        i = head_index + 1
        if i < len(words) and words[i].value.lower() == "pip":
            plan.verb = words[i + 1].value.lower() if i + 1 < len(words) else None
    return plan


def _uv_is_mutation(plan: _ChunkPlan) -> bool:
    return plan.kind == "uv" and (plan.verb or "").lower() in _UV_MUTATION_VERBS


def _plan_is_mutation(plan: _ChunkPlan) -> bool:
    if plan.wrapper is not None:
        return plan.wrapper_mutates
    if plan.kind == "pip":
        return (plan.verb or "").lower() in _PIP_MUTATION_VERBS
    if plan.kind in {"python", "py"}:
        return bool(plan.pip_module) and (plan.pip_verb or "").lower() in _PIP_MUTATION_VERBS
    if plan.kind == "uv":
        return _uv_is_mutation(plan)
    return False


_PIP_DESTINATION_LONG_OPTIONS = ("--target", "--prefix", "--root")
_PIP_DESTINATION_ENV_KEYS = ("PIP_TARGET", "PIP_PREFIX", "PIP_ROOT")
_ENV_PREFIX_COMMANDS = frozenset({"env", "set", "export", "setx"})


def _plan_has_destination_override(plan: _ChunkPlan) -> bool:
    if plan.kind not in {"python", "py", "pip", "uv"}:
        return False
    for word in plan.words[plan.head_index + 1:]:
        val = word.value.strip().lower()
        if val == "--":
            break
        if val in _PIP_DESTINATION_LONG_OPTIONS or val == "-t":
            return True
        if any(val.startswith(f"{name}=") for name in _PIP_DESTINATION_LONG_OPTIONS):
            return True
        if val.startswith("-t") and not val.startswith("--"):
            return True
    return False


def _words_have_destination_env_assignment(words: list[_ShellWord]) -> bool:
    for idx, word in enumerate(words):
        raw = word.value.strip().strip("'\"")
        if not _ENV_ASSIGN_RE.match(raw):
            continue
        name, _, env_value = raw.partition("=")
        if name.upper() not in _PIP_DESTINATION_ENV_KEYS or not env_value.strip():
            continue
        if idx == 0:
            return True
        if any(w.value.strip().lower() in _ENV_PREFIX_COMMANDS for w in words[:idx]):
            return True
        if all(_ENV_ASSIGN_RE.match(w.value.strip()) for w in words[:idx]):
            return True
    return False


def _plan_has_destination_env_assignment(plan: _ChunkPlan) -> bool:
    return _words_have_destination_env_assignment(plan.words)


def validate_pip_target_env(env: dict[str, object] | None) -> None:
    """Fail closed when pip env vars override interpreter/destination for installs."""
    if not env:
        return
    for key, value in env.items():
        if not isinstance(key, str):
            continue
        upper = key.upper()
        if upper not in _PIP_DESTINATION_ENV_KEYS and upper not in _PIP_INTERPRETER_ENV_KEYS:
            continue
        if value is None:
            continue
        if str(value).strip():
            if upper in _PIP_INTERPRETER_ENV_KEYS:
                raise RuntimeError(
                    "pip isolation failed: pip interpreter override environment "
                    f"variable {upper} is not allowed"
                )
            raise RuntimeError(
                "pip isolation failed: explicit install destination environment "
                f"variable {upper} is not allowed"
            )


_PIP_INTERPRETER_ENV_KEYS = ("PIP_PYTHON",)
_PIP_CONFIG_DESTINATION_KEYS = ("target", "prefix", "root")
_PIP_CONFIG_DESTINATION_SECTIONS = ("install", "global")
_PIP_CONFIG_FILENAMES = ("pip.ini", "pip.conf")


def _env_value_case_insensitive(env: Mapping[str, object], name: str) -> str | None:
    upper = name.upper()
    for key, value in env.items():
        if not isinstance(key, str) or key.upper() != upper:
            continue
        if value is None:
            return None
        text = str(value).strip()
        return text or None
    return None


def _pip_config_file_candidates(env: Mapping[str, object]) -> list[Path]:
    """Config files pip loads for an explicit ``PIP_CONFIG_FILE`` override."""
    raw = _env_value_case_insensitive(env, "PIP_CONFIG_FILE")
    if not raw:
        return []
    candidate = Path(raw).expanduser()
    if candidate.is_dir():
        return [candidate / name for name in _PIP_CONFIG_FILENAMES]
    return [candidate]


def _env_values_across(envs: Sequence[object], name: str) -> list[str]:
    """Distinct values of *name* across every env map plus the host env.

    An explicit env map travels to the subprocess, so pip resolves default
    config locations from the overridden value; the host value is kept in
    the set as well so a disagreeing map cannot hide either location.
    """
    values: list[str] = []
    for env in envs:
        if isinstance(env, Mapping):
            value = _env_value_case_insensitive(env, name)
            if value and value not in values:
                values.append(value)
    host = os.environ.get(name)
    if host and host not in values:
        values.append(host)
    return values


def _default_pip_config_paths(*envs: object) -> list[Path]:
    """Config file locations pip reads when no ``PIP_CONFIG_FILE`` is set.

    Locations are derived per environment value: an explicit env map that
    overrides ``APPDATA``/``USERPROFILE``/``HOME`` moves where pip looks in
    the subprocess, so every distinct derivation is scanned and an override
    cannot move the config file out of the verified set.
    """
    paths: list[Path] = []
    if os.name == "nt":
        for appdata in _env_values_across(envs, "APPDATA"):
            paths.append(Path(appdata) / "pip" / "pip.ini")
        for profile in _env_values_across(envs, "USERPROFILE"):
            paths.append(Path(profile) / "pip" / "pip.ini")
        program_data = _env_values_across(envs, "PROGRAMDATA") or ["C:\\ProgramData"]
        for data_root in program_data:
            paths.append(Path(data_root) / "pip" / "pip.ini")
    else:
        paths.append(Path("/etc/pip.conf"))
        homes = _env_values_across(envs, "HOME") or [str(Path.home())]
        xdgs = _env_values_across(envs, "XDG_CONFIG_HOME")
        if xdgs:
            for xdg in xdgs:
                paths.append(Path(xdg) / "pip" / "pip.conf")
        else:
            for home in homes:
                paths.append(Path(home) / ".config" / "pip" / "pip.conf")
        for home in homes:
            paths.append(Path(home) / ".pip" / "pip.conf")
    return paths


def _scan_pip_config_file(path: Path) -> str | None:
    """Return an offender note when *path* redirects the pip install target.

    Unreadable or unparseable files also count: pip itself would fail on
    them, and an unreadable config means isolation cannot be verified.
    Non-UTF-8 encodings (a GBK ``pip.ini`` saved by a locale-default editor)
    cannot be verified by this scanner either, so they fail closed as well.
    ``parser.read`` would silently skip unopenable files and let decode
    errors escape, hence the explicit ``open`` + ``read_file``.
    """
    if not path.is_file():
        return None
    parser = configparser.RawConfigParser(strict=False)
    try:
        with path.open(encoding="utf-8-sig") as handle:
            parser.read_file(handle, source=str(path))
    except (OSError, UnicodeDecodeError, configparser.Error) as exc:
        return f"{path} is unreadable ({exc.__class__.__name__}) so isolation cannot be verified"
    for section in _PIP_CONFIG_DESTINATION_SECTIONS:
        if not parser.has_section(section):
            continue
        for key in _PIP_CONFIG_DESTINATION_KEYS:
            try:
                value = parser.get(section, key)
            except configparser.NoOptionError:
                continue
            if value and str(value).strip():
                return f"{path} sets [{section}] {key}"
    return None


def pip_config_destination_offenders(envs: Sequence[object]) -> list[str]:
    """Scan pip config files reachable from *envs* plus default locations.

    Default locations are re-derived from *envs* so overrides of
    ``APPDATA``/``USERPROFILE``/``HOME`` cannot bypass the scan.
    """
    candidates: list[Path] = list(_default_pip_config_paths(*envs))
    for env in envs:
        if isinstance(env, Mapping):
            candidates.extend(_pip_config_file_candidates(env))
    offenders: list[str] = []
    seen: set[str] = set()
    for path in candidates:
        key = _normalized_path_key(str(path))
        if key in seen:
            continue
        seen.add(key)
        offender = _scan_pip_config_file(path)
        if offender:
            offenders.append(offender)
    return offenders


def validate_pip_install_environment(*envs: object) -> None:
    """Fail closed when pip env vars or config files could redirect installs.

    Covers destination overrides (``PIP_TARGET`` and friends), interpreter
    overrides (``PIP_PYTHON``) and ``[install]``/``[global]`` destination
    keys in pip configuration files (locations derived from the passed
    environments plus the host defaults, and any ``PIP_CONFIG_FILE`` found
    in the passed environments).
    """
    for env in envs:
        validate_pip_target_env(env)
    offenders = pip_config_destination_offenders(envs)
    if offenders:
        raise RuntimeError(
            "pip isolation failed: pip configuration redirects the install "
            f"destination and is not allowed: {offenders[0][:200]}"
        )


def get_runtime_scripts_dir() -> Path:
    """Scripts/bin directory of the isolation venv (PATH injection target)."""
    return _venv_scripts_dir(get_runtime_venv_dir())


def _destination_override_offenders(command: str, *, depth: int = 0) -> list[str]:
    offenders: list[str] = []
    command_mutates = is_pip_mutation_command(command)
    for chunk_text, sep in _split_shell_chunks(command):
        plan = _analyze_chunk(chunk_text, sep)
        if plan is None:
            if command_mutates and _words_have_destination_env_assignment(
                _tokenize_shell_chunk(chunk_text)
            ):
                offenders.append(chunk_text.strip())
            continue
        if command_mutates and _plan_has_destination_env_assignment(plan):
            offenders.append(chunk_text.strip())
            continue
        if plan.wrapper is not None:
            if depth >= _MAX_WRAPPER_DEPTH:
                continue
            inner = _destination_override_offenders(
                plan.wrapper.payload, depth=depth + 1
            )
            if inner:
                offenders.append(chunk_text.strip())
            continue
        if not _plan_is_mutation(plan):
            continue
        if _plan_has_destination_override(plan):
            offenders.append(chunk_text.strip())
    return offenders


def _plan_needs_venv_creation(plan: _ChunkPlan) -> bool:
    if plan.wrapper is not None:
        return plan.wrapper_needs_venv
    if plan.kind == "pip":
        return _plan_is_mutation(plan)
    if plan.kind in {"python", "py"}:
        return _plan_is_mutation(plan)
    if plan.kind == "uv":
        return _uv_is_mutation(plan)
    return False


def _pip_option_start_index(plan: _ChunkPlan) -> int:
    if plan.kind == "pip":
        return plan.head_index + 1
    if plan.kind not in {"python", "py"}:
        return plan.head_index + 1
    words = plan.words
    i = plan.head_index + 1
    if plan.kind == "py":
        while i < len(words) and _PY_LAUNCHER_VERSION_FLAG_RE.match(words[i].value):
            i += 1
    while i < len(words):
        tok = words[i].value
        if tok == "-m":
            if i + 1 < len(words) and words[i + 1].value.lower() in {"pip", "pip.exe"}:
                return i + 2
            break
        if tok in {"-X", "-W"} and i + 1 < len(words):
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        break
    return plan.head_index + 1


def _python_option_replacements(
    words: list[_ShellWord],
    start: int,
    runtime_py: Path,
) -> tuple[bool, list[tuple[int, int, str]]]:
    """Find ``--python``/``--python=`` options and redirect non-runtime values."""
    runtime_norm = _normalized_path_key(str(runtime_py))
    runtime_quoted = _quote_for_shell(runtime_py)
    found = False
    replacements: list[tuple[int, int, str]] = []
    i = max(start, 0)
    while i < len(words):
        word = words[i]
        val = word.value
        if val == "--python":
            found = True
            if i + 1 < len(words):
                target = words[i + 1]
                if _normalized_path_key(target.value) != runtime_norm:
                    replacements.append((target.start, target.end, runtime_quoted))
                i += 2
                continue
            i += 1
            continue
        if val.startswith("--python="):
            found = True
            target = val.split("=", 1)[1]
            if _normalized_path_key(target) != runtime_norm:
                replacements.append(
                    (word.start, word.end, f"--python={runtime_quoted}")
                )
        i += 1
    return found, replacements


def _has_conflicting_python_option(
    words: list[_ShellWord],
    start: int,
    runtime_py: Path,
) -> bool:
    runtime_norm = _normalized_path_key(str(runtime_py))
    i = max(start, 0)
    while i < len(words):
        val = words[i].value
        if val == "--python":
            if i + 1 >= len(words):
                return True
            if _normalized_path_key(words[i + 1].value) != runtime_norm:
                return True
            i += 2
            continue
        if val.startswith("--python="):
            target = val.split("=", 1)[1]
            if _normalized_path_key(target) != runtime_norm:
                return True
        i += 1
    return False


def _runtime_invocation(runtime_py: Path, shell: str | None, had_call_operator: bool) -> str:
    quoted = _quote_for_shell(runtime_py)
    if shell == "powershell" and not had_call_operator:
        return f"& {quoted}"
    return quoted


_INTERPRETER_ENTRY_NAMES = frozenset(
    {"python", "pythonw", "python3", "py", "pip", "pip3"}
)
_INTERPRETER_ENTRY_RE = re.compile(r"^(?:python|pip)\d")


def _isolation_entry_points(venv_dir: Path) -> dict[str, Path]:
    """Map lowercase entry names to executables in the isolation Scripts dir.

    console_scripts wrappers installed by pip are invisible to the plan
    parser (a bare ``mytool`` head is not python/pip); this index lets the
    rewrite layer resolve them.  Interpreter/activation helpers shipped with
    every venv are excluded -- python/pip heads have their own plan kinds and
    ``activate`` must keep its shell-source semantics.
    """
    scripts = _venv_scripts_dir(venv_dir)
    try:
        candidates = list(scripts.iterdir())
    except OSError:
        return {}
    entries: dict[str, Path] = {}
    for path in candidates:
        if not path.is_file():
            continue
        name = path.name.lower()
        if os.name == "nt":
            if not name.endswith((".exe", ".bat", ".cmd")):
                continue
            key = path.stem.lower()
        else:
            if not os.access(path, os.X_OK):
                continue
            key = name
        if key in _INTERPRETER_ENTRY_NAMES or _INTERPRETER_ENTRY_RE.match(name):
            continue
        if name.startswith("activate"):
            continue
        entries.setdefault(key, path)
    return entries


def _rewrite_entry_point_chunk(
    chunk_text: str,
    entries: dict[str, Path],
    shell: str | None,
) -> str | None:
    """Replace a bare entry-point head word with its isolation Scripts path.

    Returns None when the chunk does not invoke an indexed entry point; the
    surrounding words (arguments, pipes) are preserved verbatim.
    """
    words = _tokenize_shell_chunk(chunk_text)
    head = _command_head_tokens(words)
    if head is None:
        return None
    _index, head_word, had_call = head
    key = head_word.value.strip().lower()
    target = entries.get(key)
    if target is None and key.endswith((".exe", ".bat", ".cmd")):
        target = entries.get(Path(key).stem)
    if target is None:
        return None
    invocation = _quote_for_shell(target)
    if shell == "powershell" and not had_call:
        invocation = f"& {invocation}"
    return _apply_span_replacements(chunk_text, [(head_word.start, head_word.end, invocation)])


def _apply_span_replacements(text: str, replacements: list[tuple[int, int, str]]) -> str:
    if not replacements:
        return text
    out = text
    for start, end, repl in sorted(replacements, key=lambda item: item[0], reverse=True):
        out = out[:start] + repl + out[end:]
    return out


def _render_wrapper_payload(
    payload: str, wrapper: _ShellWrapper, outer_shell: str | None
) -> str:
    if wrapper.quote is None:
        return payload
    if outer_shell == "powershell":
        return "'" + payload.replace("'", "''") + "'"
    if outer_shell == "cmd":
        return payload
    return shlex.quote(payload)


def _rewrite_command_segments(
    command: str,
    *,
    shell: str | None,
    runtime_venv: Path,
    runtime_py: Path,
    venv_ready: bool,
    rewrite_non_mutation: bool = True,
    depth: int = 0,
) -> str:
    out_parts: list[str] = []
    for chunk_text, sep in _split_shell_chunks(command):
        plan = _analyze_chunk(chunk_text, sep, depth=depth)
        if plan is None:
            out_parts.append(chunk_text)
        else:
            out_parts.append(
                _rewrite_chunk(
                    plan,
                    runtime_venv,
                    runtime_py,
                    shell=shell,
                    venv_ready=venv_ready,
                    rewrite_non_mutation=rewrite_non_mutation,
                    depth=depth,
                )
            )
        out_parts.append(sep)
    return "".join(out_parts)


def _rewrite_chunk(
    plan: _ChunkPlan,
    runtime_venv: Path,
    runtime_py: Path,
    *,
    shell: str | None,
    venv_ready: bool,
    rewrite_non_mutation: bool = True,
    depth: int = 0,
) -> str:
    text = plan.text
    if not text.strip():
        return text

    if plan.wrapper is not None:
        wrapper = plan.wrapper
        inner_shell = wrapper.inner_shell if wrapper.inner_shell is not None else shell
        rewritten_payload = _rewrite_command_segments(
            wrapper.payload,
            shell=inner_shell,
            runtime_venv=runtime_venv,
            runtime_py=runtime_py,
            venv_ready=venv_ready,
            rewrite_non_mutation=rewrite_non_mutation,
            depth=depth + 1,
        )
        if rewritten_payload == wrapper.payload:
            return text
        rendered = _render_wrapper_payload(rewritten_payload, wrapper, outer_shell=shell)
        return wrapper.prefix + rendered + wrapper.suffix

    if plan.kind in {"python", "py"}:
        if plan.target not in {"bare", "bundled", "runtime"}:
            return text
        mutates = _plan_is_mutation(plan)
        if not mutates and not rewrite_non_mutation:
            return text
        if not mutates and (not venv_ready or plan.target == "runtime"):
            return text
        replacements: list[tuple[int, int, str]] = []
        if plan.target != "runtime":
            invocation = _runtime_invocation(runtime_py, shell, plan.had_call_operator)
            replacements.append((plan.head.start, plan.head.end, invocation))
            if plan.kind == "py":
                for idx in range(plan.head_index + 1, len(plan.words)):
                    word = plan.words[idx]
                    if _PY_LAUNCHER_VERSION_FLAG_RE.match(word.value):
                        replacements.append((word.start, word.end, ""))
                    else:
                        break
        if mutates:
            _, option_replacements = _python_option_replacements(
                plan.words, _pip_option_start_index(plan), runtime_py
            )
            replacements.extend(option_replacements)
        if not replacements:
            return text
        return _apply_span_replacements(text, replacements)

    if plan.kind == "pip":
        if plan.target not in {"bare", "bundled", "runtime"}:
            return text
        mutates = _plan_is_mutation(plan)
        if mutates:
            if not venv_ready:
                return text
        elif not rewrite_non_mutation or not venv_ready or plan.target == "runtime":
            return text
        replacements = []
        if plan.target != "runtime":
            invocation = _runtime_invocation(runtime_py, shell, plan.had_call_operator)
            replacements.append(
                (plan.head.start, plan.head.end, f"{invocation} -m pip")
            )
        if mutates:
            _, option_replacements = _python_option_replacements(
                plan.words, _pip_option_start_index(plan), runtime_py
            )
            replacements.extend(option_replacements)
        if not replacements:
            return text
        return _apply_span_replacements(text, replacements)

    if plan.kind == "uv":
        if not _uv_is_mutation(plan) or not venv_ready:
            return text
        words = plan.words
        i = plan.head_index + 1
        if i >= len(words) or words[i].value.lower() != "pip":
            return text
        verb_index = i + 1
        if verb_index >= len(words):
            return text
        if words[verb_index].value.lower() not in _UV_MUTATION_VERBS:
            return text
        found, replacements = _python_option_replacements(
            words, plan.head_index + 1, runtime_py
        )
        if found:
            if not replacements:
                return text
            return _apply_span_replacements(text, replacements)
        runtime_quoted = _quote_for_shell(runtime_py)
        insertion = f" --python {runtime_quoted}"
        return _apply_span_replacements(
            text,
            [(words[verb_index].end, words[verb_index].end, insertion)],
        )

    return text


def _powershell_guard_prefix(runtime_venv: Path, runtime_site: Path | None) -> str:
    venv_str = str(runtime_venv).replace("'", "''")
    scripts_str = str(_venv_scripts_dir(runtime_venv)).replace("'", "''")
    parts = [
        f"$env:VIRTUAL_ENV = '{venv_str}'",
        f"$env:PATH = '{scripts_str}' + ';' + $env:PATH",
        "$env:PIP_REQUIRE_VIRTUALENV = '1'",
    ]
    if runtime_site is not None and runtime_site.is_dir():
        site_str = str(runtime_site.resolve()).replace("'", "''")
        parts.append(f"$env:PYTHONPATH = '{site_str}' + ';' + $env:PYTHONPATH")
    return "; ".join(parts) + "; "


def rewrite_shell_command(
    command: str,
    *,
    shell: str | None = None,
    rewrite_non_mutation: bool = True,
) -> str:
    """Rewrite shell commands so python/pip/uv invocations use isolation_venv.

    The rewrite is quote-aware and only targets bare/bundled interpreters or
    package managers; already-isolated and unrelated commands are untouched.
    The isolation venv is created lazily, only when the command needs it.
    Once the isolation venv is ready, non-mutating default interpreter/pip
    commands are redirected too so installs and follow-up imports agree, unless
    the caller explicitly selected a project environment.
    """
    if not (command or "").strip():
        return command

    shell_kind = _normalize_shell_hint(shell)
    effective_rewrite_non_mutation = (
        rewrite_non_mutation and not command_selects_project_env(command)
    )
    raw_chunks = _split_shell_chunks(command)
    analyzed: list[tuple[str, str, _ChunkPlan | None]] = [
        (chunk_text, sep, _analyze_chunk(chunk_text, sep))
        for chunk_text, sep in raw_chunks
    ]
    has_plan = any(plan is not None for _, _, plan in analyzed)

    needs_venv = any(
        plan is not None and _plan_needs_venv_creation(plan)
        for _, _, plan in analyzed
    )
    if needs_venv:
        ensure_runtime_venv()

    venv_dir = get_runtime_venv_dir()
    runtime_py = get_runtime_python(ensure=False)
    # A leftover directory that only kept ``pyvenv.cfg`` (interrupted
    # creation, partial cleanup) is not a usable venv: rewriting benign
    # commands onto its missing interpreter would break them.  Mutating
    # commands do not rely on this fast path -- ``ensure_runtime_venv``
    # validates prefix/purelib/pip strictly (fail-closed).
    venv_ready = (venv_dir / "pyvenv.cfg").is_file() and runtime_py.is_file()

    # console_scripts entry points installed into the isolation venv are
    # unknown to the plan parser (bare ``mytool`` has no python/pip head);
    # resolve their head word to the isolation Scripts executable so
    # post-install invocations work, unless a project env was selected.
    entry_points: dict[str, Path] | None = (
        _isolation_entry_points(venv_dir)
        if any(plan is None for _, _, plan in analyzed)
        and effective_rewrite_non_mutation
        and venv_ready
        else None
    )

    out_parts: list[str] = []
    entry_rewritten = False
    for chunk_text, sep, plan in analyzed:
        if plan is None:
            if entry_points:
                replacement = _rewrite_entry_point_chunk(
                    chunk_text, entry_points, shell_kind
                )
                if replacement is not None:
                    out_parts.append(replacement)
                    entry_rewritten = True
                else:
                    out_parts.append(chunk_text)
            else:
                out_parts.append(chunk_text)
        else:
            out_parts.append(
                _rewrite_chunk(
                    plan,
                    venv_dir,
                    runtime_py,
                    shell=shell_kind,
                    venv_ready=venv_ready,
                    rewrite_non_mutation=effective_rewrite_non_mutation,
                )
            )
        out_parts.append(sep)
    rewritten = "".join(out_parts)
    if not has_plan and not entry_rewritten:
        return command

    if shell_kind == "powershell" and venv_ready and needs_venv:
        prefix = _powershell_guard_prefix(venv_dir, _venv_site_packages(venv_dir))
        if not rewritten.lstrip().startswith(prefix):
            rewritten = prefix + rewritten
    return rewritten


def is_pip_mutation_command(command: str) -> bool:
    """Return True when the command (or any chained simple command) mutates pip packages."""
    if not (command or "").strip():
        return False
    try:
        for chunk_text, sep in _split_shell_chunks(command):
            plan = _analyze_chunk(chunk_text, sep)
            if plan is not None and _plan_is_mutation(plan):
                return True
        return False
    except Exception:  # noqa: BLE001 - defensive fallback for malformed commands
        logger.warning("[pip_env] failed to parse command: %s", command[:200])
        return _FALLBACK_PIP_MUTATION_RE.search(command) is not None


def _uv_targets_runtime(plan: _ChunkPlan, runtime_py: Path) -> bool:
    runtime_norm = _normalized_path_key(str(runtime_py))
    words = plan.words
    found = False
    i = plan.head_index + 1
    while i < len(words):
        val = words[i].value
        if val == "--python":
            found = True
            if i + 1 >= len(words):
                return False
            if _normalized_path_key(words[i + 1].value) != runtime_norm:
                return False
            i += 2
            continue
        if val.startswith("--python="):
            found = True
            if _normalized_path_key(val.split("=", 1)[1]) != runtime_norm:
                return False
        i += 1
    return found


def _plan_is_unredirected_mutation(plan: _ChunkPlan, runtime_py: Path) -> bool:
    if _plan_is_mutation(plan) and _plan_has_destination_override(plan):
        return True
    if plan.kind == "pip":
        if plan.target in {"bare", "bundled"}:
            return True
        if plan.target == "runtime":
            return _has_conflicting_python_option(
                plan.words, _pip_option_start_index(plan), runtime_py
            )
        return True
    if plan.kind in {"python", "py"}:
        if not _plan_is_mutation(plan):
            return False
        if plan.target in {"bare", "bundled"}:
            return True
        if plan.target == "runtime":
            return _has_conflicting_python_option(
                plan.words, _pip_option_start_index(plan), runtime_py
            )
        return True
    if plan.kind == "uv":
        return not _uv_targets_runtime(plan, runtime_py)
    return False


def _unredirected_pip_mutations(command: str, *, depth: int = 0) -> list[str]:
    runtime_py = get_runtime_python(ensure=False)
    offenders: list[str] = []
    for chunk_text, sep in _split_shell_chunks(command):
        plan = _analyze_chunk(chunk_text, sep)
        if plan is None:
            continue
        if plan.wrapper is not None:
            if depth >= _MAX_WRAPPER_DEPTH:
                if _plan_is_mutation(plan):
                    offenders.append(chunk_text.strip())
                continue
            inner_offenders = _unredirected_pip_mutations(
                plan.wrapper.payload, depth=depth + 1
            )
            if inner_offenders:
                offenders.append(chunk_text.strip())
            continue
        if not _plan_is_mutation(plan):
            continue
        if _plan_is_unredirected_mutation(plan, runtime_py):
            offenders.append(chunk_text.strip())
    return offenders


def ensure_isolated_shell_command(
    command: str,
    *,
    shell: str | None = None,
    rewrite_non_mutation: bool = True,
) -> str:
    """Rewrite a shell command for isolation_venv, failing closed on pip mutations.

    Non-mutating commands fall back to the original command on internal errors;
    pip-mutating commands raise RuntimeError when isolation cannot be guaranteed.
    Explicit install destination overrides (``--target`` and friends) are
    rejected so an isolated interpreter cannot be pointed at a parent/bundled
    environment.
    """
    if not (command or "").strip():
        return command
    mutates = is_pip_mutation_command(command)
    destination_offenders = _destination_override_offenders(command)
    if destination_offenders:
        raise RuntimeError(
            "pip isolation failed: explicit install destination options or "
            f"environment assignments are not allowed: {destination_offenders[0][:200]}"
        )
    try:
        rewritten = rewrite_shell_command(
            command, shell=shell, rewrite_non_mutation=rewrite_non_mutation
        )
    except Exception as exc:
        if mutates:
            raise RuntimeError(
                f"pip isolation failed for pip install command: {exc}"
            ) from exc
        logger.warning("[pip_env] command isolation skipped (%s): %s", exc, command[:200])
        return command

    destination_offenders = _destination_override_offenders(rewritten)
    if destination_offenders:
        raise RuntimeError(
            "pip isolation failed: explicit install destination options or "
            f"environment assignments are not allowed: {destination_offenders[0][:200]}"
        )
    offenders = _unredirected_pip_mutations(rewritten)
    if offenders:
        raise RuntimeError(
            "pip isolation failed: command still mutates packages outside isolation_venv: "
            f"{offenders[0][:200]}"
        )
    return rewritten


def _parse_package_name(spec: str) -> str | None:
    spec = (spec or "").strip()
    if not spec or spec.startswith("-"):
        return None
    # Strip PEP 508 env markers and extras
    name = re.split(r"[<>=!~;\[]", spec, maxsplit=1)[0].strip()
    return name or None


def _extract_pip_install_specs(command: str) -> list[str]:
    specs: list[str] = []
    for segment in _CHAIN_SPLIT_RE.split(command):
        segment = segment.strip()
        match = _PIP_INSTALL_ARG_RE.match(segment)
        if not match:
            continue
        tail = match.group(1) or ""
        try:
            tokens = shlex.split(tail, posix=os.name != "nt")
        except ValueError:
            tokens = tail.split()
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok in {"-r", "--requirement"} and i + 1 < len(tokens):
                i += 2
                continue
            if tok.startswith("-"):
                if tok in {"-e", "--editable"} and i + 1 < len(tokens):
                    i += 2
                    continue
                i += 1
                continue
            specs.append(tok)
            i += 1
    return specs


def _pip_show_version(package: str) -> str | None:
    try:
        result = subprocess.run(
            get_runtime_pip_argv("show", package),
            capture_output=True,
            text=True,
            timeout=60,
            env=runtime_subprocess_env(),
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0:
        return None
    for line in (result.stdout or "").splitlines():
        if line.lower().startswith("version:"):
            return line.split(":", 1)[1].strip()
    return None


def _package_installed_in_venv(package: str) -> bool:
    return _pip_show_version(package) is not None


def _is_unpinned_install_spec(spec: str) -> bool:
    return "==" not in spec and ">=" not in spec and "<=" not in spec


def check_install_version_warnings(specs: Sequence[str]) -> list[str]:
    warnings: list[str] = []
    ensure_runtime_venv()
    venv_label = str(get_runtime_venv_dir())
    for spec in specs:
        pkg = _parse_package_name(spec)
        if not pkg:
            continue
        installed = _pip_show_version(pkg)
        if not installed:
            continue
        requested_version = None
        version_match = re.search(r"==\s*([^\s,;]+)", spec)
        if version_match:
            requested_version = version_match.group(1).strip()
        if requested_version and requested_version != installed:
            msg = (
                f"isolation_venv 中已安装 {pkg}=={installed}，"
                f"本次将安装 {spec}，可能影响其他 agent"
            )
            logger.warning("[pip_env] %s (venv=%s)", msg, venv_label)
            warnings.append(msg)
        elif requested_version is None and _is_unpinned_install_spec(spec):
            msg = (
                f"isolation_venv 中已安装 {pkg}=={installed}，"
                f"本次 pip install 可能升级/覆盖该版本，可能影响其他 agent"
            )
            logger.warning("[pip_env] %s (venv=%s)", msg, venv_label)
            warnings.append(msg)
    return warnings


def check_command_install_warnings(command: str) -> list[str]:
    specs = _extract_pip_install_specs(command)
    return check_install_version_warnings(specs)


@dataclass
class InstallResult:
    returncode: int
    stdout: str
    stderr: str
    warnings: list[str]


def install_packages(
    packages: list[str],
    *,
    extra_args: list[str] | None = None,
) -> InstallResult:
    if not packages:
        return InstallResult(0, "", "", [])

    warnings = check_install_version_warnings(packages)
    argv = get_runtime_pip_argv("install", *packages, *(extra_args or []))
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=600,
            env=runtime_subprocess_env(),
        )
    except subprocess.TimeoutExpired as exc:
        return InstallResult(1, "", f"pip install timed out: {exc}", warnings)

    stderr = result.stderr or ""
    stdout = result.stdout or ""
    combined = f"{stdout}\n{stderr}".lower()
    if result.returncode != 0 or any(
        token in combined for token in ("error:", "conflict", "resolutionimpossible")
    ):
        logger.error(
            "[pip_env] pip install failed rc=%s packages=%s stderr=%s",
            result.returncode,
            packages,
            stderr[:500],
        )
    return InstallResult(result.returncode, stdout, stderr, warnings)


def package_installed(package: str) -> bool:
    ensure_runtime_venv()
    if _package_installed_in_venv(package):
        return True
    try:
        import importlib.metadata

        importlib.metadata.version(package)
        return True
    except Exception:
        return False
