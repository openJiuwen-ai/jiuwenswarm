# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Prepare the pinned PTC native wheel without importing V8 in the service process."""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
import hashlib
import importlib
from importlib.machinery import PathFinder
from importlib.util import module_from_spec
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import ModuleType
import uuid
import zipfile

import httpx
from filelock import FileLock
from packaging.tags import sys_tags

from jiuwenswarm.common.ptc_native_manifest import (
    Artifact,
    MANIFEST_FILENAME,
    parse_manifest,
    select_compatible_artifact,
    verify_wheel_metadata,
)

logger = logging.getLogger(__name__)
_MODULE = "jiuwenswarm_ptc_v8"
_MANIFEST = Path(__file__).resolve().parents[1] / "resources" / MANIFEST_FILENAME
_CHUNK = 1024 * 1024
_DOWNLOAD_TIMEOUT = 110
_INSTALL_TIMEOUT = 60
_LOCK_TIMEOUT = 300
_TASK_LOCK = threading.Lock()
_TASKS: dict[Path, Future[Path | None]] = {}
_IMPORT_LOCK = threading.Lock()


class NativePreparationError(RuntimeError):
    """The pinned PTC runtime could not be prepared for this interpreter."""


def _select_artifact() -> Artifact | None:
    if not _MANIFEST.is_file():
        return None
    artifacts = parse_manifest(json.loads(_MANIFEST.read_text(encoding="utf-8")))
    artifact = select_compatible_artifact(artifacts, sys_tags())
    if artifact is None:
        raise NativePreparationError("No compatible PTC native wheel for this interpreter")
    return artifact


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(_CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _verify_wheel(path: Path, artifact: Artifact) -> None:
    if path.stat().st_size != artifact.size or _sha256(path) != artifact.sha256:
        raise NativePreparationError("PTC wheel length or SHA-256 mismatch")
    verify_wheel_metadata(path, artifact)


def _download(artifact: Artifact, target: Path) -> None:
    last_error = None
    deadline = time.monotonic() + _DOWNLOAD_TIMEOUT
    with httpx.Client(timeout=httpx.Timeout(15.0, connect=10.0), follow_redirects=False) as client:
        for attempt in range(2):
            for url in artifact.urls:
                if time.monotonic() >= deadline:
                    raise NativePreparationError("PTC artifact download deadline exceeded") from last_error
                try:
                    size = 0
                    with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                        response.raise_for_status()
                        with target.open("wb") as stream:
                            for block in response.iter_bytes(64 * 1024):
                                size += len(block)
                                if size > artifact.size or time.monotonic() > deadline:
                                    raise NativePreparationError("PTC wheel download exceeded length or deadline")
                                stream.write(block)
                    _verify_wheel(target, artifact)
                    return
                except (OSError, ValueError, KeyError, zipfile.BadZipFile, httpx.HTTPError, NativePreparationError) as exc:
                    last_error = exc
                    target.unlink(missing_ok=True)
                    logger.warning("PTC artifact download attempt %s failed: %s", attempt + 1, type(exc).__name__)
    raise NativePreparationError("PTC artifact download failed") from last_error


def _install(wheel: Path, target: Path) -> None:
    # Keep uv's temporary extraction on the same local component volume.
    temp = target.parent / "uv-tmp"
    temp.mkdir()
    env = os.environ.copy()
    for key in ("TMP", "TEMP", "TMPDIR"):
        env[key] = str(temp)
    subprocess.run(
        [sys.executable, "-I", "-B", "-m", "uv", "--no-config", "--no-cache", "pip", "install",
         "--offline", "--no-index", "--no-deps", "--python", sys.executable,
         "--target", str(target), str(wheel)],
        check=True, timeout=_INSTALL_TIMEOUT, capture_output=True, env=env,
    )
    # Import only in a disposable interpreter. Do not initialize the V8 platform.
    subprocess.run(
        [sys.executable, "-I", "-B", "-c",
         "import sys, pathlib; root = pathlib.Path(sys.argv[1]).resolve(); "
         "sys.path.insert(0, str(root)); import jiuwenswarm_ptc_v8 as native; "
         "assert pathlib.Path(native.__file__).resolve().is_relative_to(root); "
         "assert callable(native.NativeV8Session) and callable(native.init_v8_platform)", str(target)],
        check=True, timeout=30, capture_output=True,
    )


def _installed_hashes(installed: Path) -> dict[str, str]:
    return {path.relative_to(installed).as_posix(): _sha256(path)
            for path in installed.rglob("*") if path.is_file() and "__pycache__" not in path.parts}


def _ready_path(cache: Path, artifact: Artifact) -> Path | None:
    try:
        receipt = json.loads((cache / "ready.json").read_text(encoding="utf-8"))
        generation = receipt["generation"]
        if uuid.UUID(hex=generation).hex != generation or receipt["filename"] != artifact.filename:
            return None
        if receipt["sha256"] != artifact.sha256:
            return None
        installed = cache / generation / "installed"
        if installed.is_dir() and receipt["files"] and _installed_hashes(installed) == receipt["files"]:
            return installed
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def _prepare(root: Path) -> Path | None:
    # Windows wheel filenames and cache hashes can exceed the legacy 260-char limit.
    if os.name == "nt":
        absolute = os.path.abspath(root)
        if not absolute.startswith("\\\\?\\"):
            prefix = "\\\\?\\UNC\\" if absolute.startswith("\\\\") else "\\\\?\\"
            root = Path(prefix + (absolute[2:] if absolute.startswith("\\\\") else absolute))
    try:
        artifact = _select_artifact()
        if artifact is None:
            return None
        cache = root / str(artifact.version) / artifact.sha256
        cache.mkdir(parents=True, exist_ok=True)
        with FileLock(str(cache / "prepare.lock"), timeout=_LOCK_TIMEOUT):
            installed = _ready_path(cache, artifact)
            if installed is not None:
                return installed
            generation = uuid.uuid4().hex
            with tempfile.TemporaryDirectory(prefix="stage-", dir=cache) as staging_dir:
                staging = Path(staging_dir)
                wheel = staging / artifact.filename
                offline = root / "wheels" / artifact.filename
                if offline.is_file():
                    try:
                        shutil.copyfile(offline, wheel)
                        _verify_wheel(wheel, artifact)
                    except (OSError, ValueError, KeyError, zipfile.BadZipFile, NativePreparationError):
                        wheel.unlink(missing_ok=True)
                        logger.warning("PTC offline artifact failed verification")
                if not wheel.is_file():
                    _download(artifact, wheel)
                for attempt in range(2):
                    install_stage = staging / f"install-{attempt}"
                    install_stage.mkdir()
                    installed = install_stage / "installed"
                    try:
                        _install(wheel, installed)
                        break
                    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                        logger.warning("PTC artifact installation attempt %s failed: %s", attempt + 1, exc)
                        if attempt == 1:
                            raise
                receipt = {"generation": generation, "filename": artifact.filename,
                           "sha256": artifact.sha256, "files": _installed_hashes(installed)}
                # Preserve existing generations (including ones held open by other workers).
                destination = cache / generation
                destination.mkdir()
                os.replace(installed, destination / "installed")
                ready = staging / "ready.json"
                ready.write_text(json.dumps(receipt), encoding="utf-8")
                os.replace(ready, cache / "ready.json")
                return destination / "installed"
    except NativePreparationError:
        raise
    except Exception as exc:
        raise NativePreparationError("PTC native runtime preparation failed") from exc


def _prepare_in_thread(root: Path, task: Future[Path | None]) -> None:
    try:
        task.set_result(_prepare(root))
    except Exception as exc:
        task.set_exception(exc)


async def prepare_native() -> Path | None:
    """Share preparation across callers and event loops; cancellation cannot stop it."""
    if not _MANIFEST.is_file():
        return None
    from jiuwenswarm.common.paths import get_root_dir

    try:
        root = get_root_dir() / "cache" / "ptc-v8"
    except Exception as exc:
        raise NativePreparationError("Cannot resolve the PTC component cache") from exc
    with _TASK_LOCK:
        task = _TASKS.get(root)
        if task is None or (task.done() and task.exception() is not None):
            task = Future()
            _TASKS[root] = task
            # An interrupted service shutdown leaves only an uncommitted staging directory.
            threading.Thread(target=_prepare_in_thread, args=(root, task),
                             name="ptc-native", daemon=True).start()
    return await asyncio.shield(asyncio.wrap_future(task))


def load_native_module(path: Path | None) -> ModuleType:
    """Load the prepared native module on first actual PTC execution only."""
    if path is None:
        if _MANIFEST.is_file():
            raise ImportError("PTC native component must be prepared before loading")
        return importlib.import_module(_MODULE)
    with _IMPORT_LOCK:
        module = sys.modules.get(_MODULE)
        if module is not None:
            if not Path(module.__file__).resolve().is_relative_to(path.resolve()):
                raise ImportError("PTC native module already loaded from another component generation")
            return module
        spec = PathFinder.find_spec(_MODULE, [str(path)])
        if spec is None or spec.loader is None:
            raise ImportError("Prepared PTC native module is missing")
        module = module_from_spec(spec)
        sys.modules[_MODULE] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(_MODULE, None)
            raise
        return module
