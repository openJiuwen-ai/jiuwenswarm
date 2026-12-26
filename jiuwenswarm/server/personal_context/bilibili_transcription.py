"""PCS-owned, optional Tiny resources and bounded native worker lifecycle."""

from __future__ import annotations

import asyncio
import base64
import contextlib
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sys
import threading
import uuid
import zipfile

import httpx
from packaging.tags import sys_tags
from packaging.utils import parse_wheel_filename

_IO_SLOT = threading.BoundedSemaphore(1)
_IO_LOCAL = threading.local()
_RESOURCE_DIR = Path(__file__).resolve().parents[2] / "resources"
_SELECTION: dict[Path, tuple[bool, dict | None]] = {}


@lru_cache(maxsize=1)
def manifest() -> dict:
    return json.loads((_RESOURCE_DIR / "bilibili-transcription.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def runtime_artifact() -> dict:
    supported = {tag: index for index, tag in enumerate(sys_tags())}
    candidates = []
    for artifact in manifest()["runtimes"]:
        tags = parse_wheel_filename(artifact["filename"])[3]
        ranks = [supported[tag] for tag in tags if tag in supported]
        if ranks:
            candidates.append((min(ranks), artifact))
    if not candidates:
        raise ValueError("platform_unsupported")
    return min(candidates, key=lambda item: item[0])[1]


def resource_root(home: Path) -> Path:
    from jiuwenswarm.server.personal_context.host_api import _reject_symlink_chain

    path = home / "state" / "bilibili-transcription"
    _reject_symlink_chain(path)
    return path


def selected(home: Path) -> bool:
    return (resource_root(home) / "local.json").exists()


def installed(home: Path) -> dict | None:
    """Read a small receipt, never hash the model or load native code here."""
    root = resource_root(home)
    try:
        receipt = root / "local.json"
        if receipt.stat().st_size > 4096:
            return None
        value = json.loads(receipt.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not isinstance(value.get("native"), str):
            return None
        artifact = runtime_artifact()
        native_name = value["native"]
        prefix = artifact["sha256"] + "-"
        if value["model"] != manifest()["model"]["sha256"]:
            return None
        if not native_name.startswith(prefix) or len(native_name) != len(prefix) + 32:
            return None
        if any(c not in "0123456789abcdef" for c in native_name[len(prefix):]):
            return None
        model = root / (value["model"] + ".bin")
        native = root / native_name
        from jiuwenswarm.server.personal_context.host_api import _reject_symlink_chain

        _reject_symlink_chain(model)
        _reject_symlink_chain(native)
        if model.stat().st_size != manifest()["model"]["size"] or not native.is_dir():
            return None
        return {"model": str(model), "native": str(native),
                "key": f"{manifest()['engine']}:{value['model']}:zh"}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def cached_selection(home: Path) -> tuple[bool, dict | None] | None:
    """Synchronous Core fingerprints must only consult this memory snapshot."""
    return _SELECTION.get(home)


async def refresh_selection(home: Path) -> tuple[bool, dict | None]:
    def read():
        chosen = selected(home)
        return chosen, installed(home) if chosen else None

    try:
        value = await run_io(read)
    except Exception:
        _SELECTION.pop(home, None)
        raise
    _SELECTION[home] = value
    return value


def _check_io() -> None:
    cancelled = getattr(_IO_LOCAL, "cancelled", None)
    if cancelled is not None and cancelled.is_set():
        raise OSError("resource_operation_cancelled")


async def run_io(function, *args, wait_for_slot=False, on_cancel=None):
    """A private non-queuing slot prevents slow resource disks occupying PCS I/O."""
    if not wait_for_slot and not _IO_SLOT.acquire(blocking=False):
        raise OSError("resources_busy")
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    cancelled = threading.Event()

    def deliver(value, error):
        if not future.done():
            future.set_exception(error) if error else future.set_result(value)

    def work():
        _IO_LOCAL.cancelled = cancelled
        value, error = None, None
        acquired = not wait_for_slot
        try:
            if not acquired:
                acquired = _IO_SLOT.acquire(timeout=2)
                if not acquired:
                    raise OSError("resources_busy")
            _check_io()
            value = function(*args)
        except Exception as exc:
            error = exc
        finally:
            if cancelled.is_set() and on_cancel is not None:
                with contextlib.suppress(OSError):
                    on_cancel()
            if acquired:
                _IO_SLOT.release()
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(deliver, value, error)

    threading.Thread(target=work, daemon=True, name="pcs-bilibili-resources").start()
    try:
        return await asyncio.wait_for(future, 3)
    finally:
        cancelled.set()


def _verify(path: Path, artifact: dict) -> bool:
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size != artifact["size"]:
            return False
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                _check_io()
                digest.update(block)
        return digest.hexdigest() == artifact["sha256"]
    except FileNotFoundError:
        return False


def _append(path: Path, block: bytes) -> None:
    _check_io()
    with path.open("ab") as stream:
        stream.write(block)


def _append_import(upload: dict, block: bytes) -> None:
    try:
        if not upload["cancelled"].is_set():
            _append(upload["path"], block)
    finally:
        if upload["cancelled"].is_set():
            upload["path"].unlink(missing_ok=True)


def _extract(wheel: Path, destination: Path) -> None:
    total = 0
    with zipfile.ZipFile(wheel) as archive:
        for member in archive.infolist():
            _check_io()
            path = PurePosixPath(member.filename)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("invalid_runtime")
            if "\\" in member.filename or ":" in member.filename:
                raise ValueError("invalid_runtime")
            total += member.file_size
            if total > 64 * 1024 * 1024:
                raise ValueError("invalid_runtime")
            parts = path.parts
            # Wheels put Windows DLLs under .data/platlib; relocate them as pip does.
            if len(parts) >= 3 and parts[0].endswith(".data") and parts[1] in {"platlib", "purelib"}:
                parts = parts[2:]
            target = destination.joinpath(*parts)
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)


async def run_worker(resources: dict, folder: Path, *, audio: Path | None = None, io=run_io) -> str:
    """Launch and reap only this operation's short-lived native inference process."""
    plan = {**resources, "audio": str(audio) if audio else None, "output": str(folder / "result.json")}
    plan_path = folder / "request.json"
    await io(plan_path.write_text, json.dumps(plan), "utf-8")
    options = {"creationflags": 0x08000000} if os.name == "nt" else {}
    process = await asyncio.create_subprocess_exec(
        sys.executable, str(_RESOURCE_DIR / "bilibili_inference.py"), str(plan_path),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, **options,
    )
    try:
        async with asyncio.timeout(30):
            await process.wait()
        if process.returncode:
            raise ValueError("inference_failed")
        result_path = folder / "result.json"
        if (await io(result_path.stat)).st_size > 256 * 1024:
            raise ValueError("inference_failed")
        result = json.loads(await io(result_path.read_text, "utf-8"))
        return result["text"]
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), 1)


async def component_status(state) -> dict:
    progress = state.get("install_progress", None)
    task = state.get("install_task", None)
    if task is not None and not task.done():
        return dict(progress)
    try:
        artifact = await run_io(runtime_artifact)
        chosen, resources = await refresh_selection(state["home"])
        if resources:
            return {"state": "ready", "model": "Tiny", "local_selected": chosen,
                    "downloaded_bytes": 0, "total_bytes": 0}
        if progress and progress.get("state") != "ready":
            return {**progress, "local_selected": chosen}
        return {"state": "not_installed", "model": "Tiny", "downloaded_bytes": 0,
                "local_selected": chosen, "total_bytes": manifest()["model"]["size"] + artifact["size"]}
    except Exception:
        return {"state": "unavailable", "reason": "resources_unavailable"}


async def _download(state, artifact: dict, target: Path, folder: Path, io=run_io) -> None:
    if await io(_verify, target, artifact):
        return
    temporary = folder / artifact["filename"]
    bundled = _RESOURCE_DIR / "bilibili-transcription" / artifact["filename"]
    if await io(_verify, bundled, artifact):
        await io(shutil.copyfile, bundled, temporary)
        if not await io(_verify, temporary, artifact):
            raise ValueError("checksum_mismatch")
    else:
        for index, url in enumerate(artifact["urls"]):
            try:
                await io(temporary.write_bytes, b"")
                progress = state["install_progress"]
                progress.update(state="downloading", downloaded_bytes=0, total_bytes=artifact["size"],
                                component="model" if artifact is manifest()["model"] else "runtime")
                async with asyncio.timeout(300):
                    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
                        async with client.stream("GET", url) as response:
                            response.raise_for_status()
                            async for block in response.aiter_bytes(256 * 1024):
                                progress["downloaded_bytes"] += len(block)
                                if progress["downloaded_bytes"] > artifact["size"]:
                                    raise ValueError("checksum_mismatch")
                                await io(_append, temporary, block)
                progress["state"] = "verifying"
                if not await io(_verify, temporary, artifact):
                    raise ValueError("checksum_mismatch")
                break
            except (httpx.HTTPError, ValueError, TimeoutError):
                if index == len(artifact["urls"]) - 1:
                    raise
    await io(temporary.replace, target)


def _activate(root: Path, native: Path) -> None:
    temporary = root / f"receipt-{uuid.uuid4().hex}.tmp"
    try:
        receipt = {"model": manifest()["model"]["sha256"], "native": native.name}
        temporary.write_text(json.dumps(receipt), encoding="utf-8")
        _check_io()
        temporary.replace(root / "local.json")
    finally:
        temporary.unlink(missing_ok=True)


async def _install(state, *, imported: Path | None = None) -> None:
    root, folder, native, activated = None, None, None, False

    def cleanup():
        if native is not None and not activated:
            # Receipt replacement can finish just as the caller is cancelled.
            # Preserve an activated runtime even if its acknowledgement was lost.
            try:
                receipt = json.loads((root / "local.json").read_text(encoding="utf-8"))
            except FileNotFoundError:
                receipt = {}
            except (OSError, ValueError):
                receipt = {"native": native.name}
            if isinstance(receipt, dict) and receipt.get("native") != native.name:
                shutil.rmtree(native, ignore_errors=True)
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)
        if imported is not None:
            imported.unlink(missing_ok=True)

    async def io(function, *args):
        return await run_io(function, *args, on_cancel=cleanup)

    try:
        async with asyncio.timeout(660):
            from jiuwenswarm.common.asr_client import _find_ffmpeg

            if not await io(_find_ffmpeg):
                raise ValueError("audio_decoder_unavailable")
            root = await io(resource_root, state["home"])
            await io(root.mkdir, 0o700, True, True)
            folder = root / f".install-{uuid.uuid4().hex}"
            await io(folder.mkdir, 0o700)
            artifact, model = await io(lambda: (runtime_artifact(), manifest()["model"]))
            model_path = root / (model["sha256"] + ".bin")
            if imported:
                if not await io(_verify, imported, model):
                    raise ValueError("checksum_mismatch")
                await io(imported.replace, model_path)
            else:
                await _download(state, model, model_path, folder, io)
            wheel = root / artifact["filename"]
            await _download(state, artifact, wheel, folder, io)
            native = root / (artifact["sha256"] + "-" + uuid.uuid4().hex)
            await io(_extract, wheel, native)
            state["install_progress"]["state"] = "verifying"
            await run_worker({"model": str(model_path), "native": str(native)}, folder, io=io)
            await io(_activate, root, native)
            activated = True
            _SELECTION[state["home"]] = (True, {"model": str(model_path), "native": str(native),
                                           "key": f"{manifest()['engine']}:{model['sha256']}:zh"})
            state["install_progress"] = {"state": "ready", "model": "Tiny"}
    except asyncio.CancelledError:
        state["install_progress"] = {"state": "cancelled", "model": "Tiny"}
    except Exception as exc:
        reason = "checksum_mismatch" if str(exc) == "checksum_mismatch" else "installation_failed"
        state["install_progress"] = {"state": "failed", "model": "Tiny", "reason": reason}
    finally:
        with contextlib.suppress(OSError, TimeoutError):
            await run_io(cleanup)


def cancel_install(state) -> None:
    task = state.get("install_task", None)
    if task is not None and not task.done():
        state["install_progress"] = {"state": "cancelled", "model": "Tiny"}
        task.cancel()
    upload = state.get("import", None)
    state["import"] = None
    if upload:
        upload["timer"].cancel()
        upload["cancelled"].set()
        state["install_progress"] = {"state": "cancelled", "model": "Tiny"}

        async def discard():
            with contextlib.suppress(OSError, TimeoutError):
                await run_io(lambda: upload["path"].unlink(missing_ok=True), wait_for_slot=True)

        asyncio.create_task(discard())


async def command(state, credentials: dict) -> None:
    """Use the existing provider RPC for Bilibili-only resource operations."""
    action = credentials.get("action")
    if action == "cancel_install" and set(credentials) == {"action"}:
        cancel_install(state)
        return
    task = state.get("install_task", None)
    if task is not None and not task.done():
        return
    if action == "install" and set(credentials) == {"action"}:
        if await run_io(installed, state["home"]):
            return
        state["install_progress"] = {"state": "downloading", "model": "Tiny"}
        state["install_task"] = asyncio.create_task(_install(state))
        return
    if action == "import_begin" and set(credentials) == {"action"}:
        cancel_install(state)
        root = await run_io(resource_root, state["home"])
        model_size = await run_io(lambda: manifest()["model"]["size"])
        await run_io(root.mkdir, 0o700, True, True)
        path = root / f"import-{uuid.uuid4().hex}.part"
        await run_io(path.write_bytes, b"", on_cancel=lambda: path.unlink(missing_ok=True))
        upload = {"path": path, "size": 0, "id": uuid.uuid4().hex, "cancelled": threading.Event()}
        state["import"] = upload

        def expire():
            if state.get("import", None) is upload:
                cancel_install(state)

        upload["expire"] = expire
        upload["timer"] = asyncio.get_running_loop().call_later(120, expire)
        state["install_progress"] = {"state": "importing", "downloaded_bytes": 0,
                                            "total_bytes": model_size, "import_id": upload["id"]}
        return
    upload = state.get("import", None)
    if action not in {"import_chunk", "import_finish"} or not upload:
        raise ValueError("credentials_invalid")
    if credentials.get("import_id") != upload["id"]:
        raise ValueError("credentials_invalid")
    if action == "import_chunk":
        if set(credentials) != {"action", "data", "offset", "import_id"}:
            raise ValueError("credentials_invalid")
        data, offset = credentials["data"], credentials["offset"]
        if not isinstance(data, str) or len(data) > 350_000 or offset != str(upload["size"]):
            raise ValueError("credentials_invalid")
        block = base64.b64decode(data, validate=True)
        if upload["size"] + len(block) > manifest()["model"]["size"]:
            raise ValueError("credentials_invalid")
        await run_io(_append_import, upload, block)
        if state.get("import", None) is not upload:
            raise ValueError("credentials_invalid")
        upload["size"] += len(block)
        upload["timer"].cancel()
        upload["timer"] = asyncio.get_running_loop().call_later(120, upload["expire"])
        state["install_progress"]["downloaded_bytes"] = upload["size"]
        return
    if set(credentials) == {"action", "import_id"}:
        upload["timer"].cancel()
        state["import"] = None
        state["install_progress"] = {"state": "verifying", "model": "Tiny"}
        state["install_task"] = asyncio.create_task(_install(state, imported=upload["path"]))
        return
    raise ValueError("credentials_invalid")
