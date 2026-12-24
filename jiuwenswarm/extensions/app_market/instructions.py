"""Read operation instructions only from a confirmed application root."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import stat
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Literal

from jiuwenswarm.common.i18n import resolved_runtime_language
from jiuwenswarm.common.schema.message import ReqMethod

from .editor_sessions import CoreRequest

logger = logging.getLogger(__name__)
PACK_TTL = 600
_ABANDONED_PACK_TTL = 3600


def read_instructions(root: Path, filename: Literal["PACK.md", "INSTALL.md"]) -> dict[str, str] | None:
    path = root / filename
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or path.resolve().parent != root.resolve():
        raise ValueError("invalid instruction file")
    raw = path.read_bytes()
    content = raw.decode("utf-8-sig")
    if not content.strip() or "\x00" in content:
        raise ValueError("invalid instruction text")
    return {"text": content, "digest": hashlib.sha256(raw).hexdigest()}


def pack_directory(market: Path, job_id: str) -> Path:
    if not isinstance(job_id, str) or not re.fullmatch("[0-9a-f]{32}", job_id):
        raise ValueError("invalid pack operation")
    return market / "pack_ops" / job_id


def pack_binding(app_id: str, owner: str, root: Path, digest: str) -> str:
    return json.dumps([app_id, owner, str(root.resolve()), digest])


def claim_pack(market: Path, job_id: str, binding: str) -> Path:
    """Consume a completed output once. Never accept a source path from the caller."""
    directory = pack_directory(market, job_id)
    if directory.resolve().parent != market.resolve() / "pack_ops":
        raise ValueError("invalid pack directory")
    ready = directory / "ready"
    if not stat.S_ISREG(ready.lstat().st_mode) or ready.read_text(encoding="utf-8") != binding:
        raise ValueError("pack operation changed")
    output = directory / "output"
    if not output.is_dir() or output.resolve() != directory.resolve() / "output":
        raise ValueError("invalid pack output")
    if ready.stat().st_mtime + PACK_TTL <= time.time():
        expire_pack(directory)
        raise ValueError("pack operation expired")
    ready.rename(directory / "claimed")
    return output


def expire_pack(directory: Path) -> None:
    """Compete with the snapshot consumer for the same marker."""
    try:
        (directory / "ready").rename(directory / "expired")
    except FileNotFoundError:
        return
    shutil.rmtree(directory, ignore_errors=True)


def schedule_pack_expiry(directory: Path, delay: float = PACK_TTL) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # Synchronous startup still checks the persisted deadline on every claim.
        return
    loop.call_later(delay, loop.run_in_executor, None, expire_pack, directory)


def recover_packs(market: Path) -> None:
    """Recover the remaining lifetime from the ready marker after a restart."""
    parent = market / "pack_ops"
    try:
        if not parent.is_dir() or parent.resolve() != market.resolve() / "pack_ops":
            return
        directories = list(parent.iterdir())
    except OSError:
        logger.warning("Cannot scan pack operations", exc_info=True)
        return
    for directory in directories:
        if not re.fullmatch("[0-9a-f]{32}", directory.name):
            continue
        try:
            if not directory.is_dir() or directory.resolve() != parent.resolve() / directory.name:
                continue
            ready = directory / "ready"
            if ready.is_file() and not ready.is_symlink():
                remaining = ready.stat().st_mtime + PACK_TTL - time.time()
                if remaining <= 0:
                    expire_pack(directory)
                else:
                    schedule_pack_expiry(directory, remaining)
            elif directory.stat().st_mtime + _ABANDONED_PACK_TTL <= time.time():
                # Allow live producers and snapshot consumers on a shared volume to finish.
                shutil.rmtree(directory, ignore_errors=True)
        except FileNotFoundError:
            continue
        except OSError:
            logger.warning("Cannot recover pack operation %s", directory.name, exc_info=True)


class InstructionError(ValueError):
    """Expose a bounded failure code without forwarding model text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def run_instructions(
    request: CoreRequest, source: Path, target: Path, text: str, *, entry: str = "",
) -> str:
    """Bind personal operations to a fresh staging project and hide it on exit."""
    from jiuwenswarm.enterprise.edition import is_enterprise

    if is_enterprise():
        return await _run_session(request, source, target, text, entry=entry)
    target = target.resolve(strict=True)
    ok, project = await request(ReqMethod.PROJECT_CREATE, {
        "name": f"app-operation-{uuid.uuid4().hex}", "work_mode": "work", "project_dir": str(target),
    })
    project_id = project.get("project_id")
    if not ok or not project_id or project_id == "default":
        raise InstructionError("instruction_workspace_failed")
    if project.get("restored"):
        raise InstructionError("instruction_workspace_failed")
    try:
        if project.get("project_dir") != str(target):
            raise InstructionError("instruction_workspace_failed")
        return await _run_session(request, source, target, text, entry=entry, project_id=project_id)
    finally:
        try:
            removed, _ = await asyncio.wait_for(request(ReqMethod.PROJECT_REMOVE, {"project_id": project_id}), 15)
            if not removed:
                logger.warning("Could not hide instruction project %s", project_id)
        except Exception:
            logger.warning("Instruction project cleanup failed", exc_info=True)


async def _run_session(
    request: CoreRequest, source: Path, target: Path, text: str, *, entry: str, project_id: str = "default",
) -> str:
    """Run one ordinary session and require a positive final acknowledgement."""
    cn = resolved_runtime_language() == "cn"
    if entry:
        task = (
            f"按 PACK.md 从 {source} 打包到空目录 {target}，保留入口相对路径 {entry}。不要修改源目录或上传。"
            if cn else
            f"Follow PACK.md to package {source} into the empty directory {target}. "
            f"Keep the entry at {entry}. Do not modify the source or upload anything."
        )
    else:
        task = (
            f"按 INSTALL.md 在已解包目录 {target} 中执行安装步骤。保留 index.html。"
            if cn else f"Follow INSTALL.md in the extracted directory {target}. Keep index.html."
        )
    if project_id != "default":
        task += (
            "只在目标目录内写入。若步骤要求在其他目录写入、提权或需要人工输入，请停止并说明原因。"
            if cn else
            " Write only inside the target directory. Stop and explain if a step requires writes elsewhere, "
            "elevation or human input."
        )
    finish = (
        "请实际执行并检查结果。仅在全部成功后回复 APP_OPERATION_OK，失败时说明原因。"
        if cn else "Execute and verify the steps. Reply only APP_OPERATION_OK on success. Explain any failure."
    )
    params = {
        "mode": "agent.work.normal", "work_mode": "work", "persist_session": False,
        "create_token": uuid.uuid4().hex,
        "project_id": project_id, "is_swarm": False,
    }
    if project_id != "default":
        params.update(project_dir=str(target), cwd=str(target), permissions_profile="automatic")
    ok, created = await request(ReqMethod.SESSION_CREATE, params)
    sid = created.get("session_id")
    if not ok or not sid:
        raise ValueError("instruction session unavailable")
    try:
        if project_id != "default":
            if created.get("projectId") != project_id or created.get("projectDir") != str(target):
                raise InstructionError("instruction_workspace_failed")
            selection = created.get("permission_selection")
            if not isinstance(selection, dict) or selection.get("profile") != "automatic":
                raise InstructionError("instruction_approval_required")
        ok, result = await asyncio.wait_for(request(ReqMethod.CHAT_SEND, {
            "session_id": sid, "mode": "agent.work.normal",
            "query": f"{task}\n{finish}\n\n{text}",
        }), timeout=600)
        if not ok and result.get("code") in {"instruction_approval_required", "instruction_interrupted"}:
            raise InstructionError(result["code"])
        if not ok or result.get("completion_state", "completed") != "completed":
            raise ValueError("instruction session incomplete")
        if str(result.get("content") or "").strip() != "APP_OPERATION_OK":
            raise ValueError("instruction session failed")
        return sid
    except (Exception, asyncio.CancelledError):
        with suppress(Exception):
            await asyncio.wait_for(request(ReqMethod.CHAT_CANCEL, {"session_id": sid, "intent": "cancel"}), 10)
        raise
