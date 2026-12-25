# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Extension package commands shared by Python and frozen desktop entry points."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import math
import re
import sys
from contextlib import asynccontextmanager, redirect_stdout
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, AsyncIterator
from zipfile import BadZipFile, ZipFile

from jiuwenswarm.common import extension_cli as control
from jiuwenswarm.common.extension_cli import merge_query_states

PACKAGE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
UNCERTAIN_CODES = frozenset({
    "REQUEST_TIMEOUT", "TRANSPORT_ERROR", "INVALID_RESPONSE", "AGENT_SERVER_TIMEOUT",
    "WS_DISCONNECTED", "WS_CLOSED", "REQUEST_ABORTED",
})


def _emit_json_result(result: dict[str, Any]) -> None:
    """Write one machine-readable result without depending on logger setup."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    record = logging.LogRecord(
        __name__, logging.INFO, __file__, 0,
        json.dumps(result, ensure_ascii=False), (), None,
    )
    try:
        handler.emit(record)
    finally:
        handler.close()


class ClientError(Exception):
    """An actionable client or service error, without connection credentials."""

    def __init__(self, code: str, message: str, payload: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.payload = payload or {}

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": str(self)}

    @property
    def uncertain(self) -> bool:
        return self.code in UNCERTAIN_CODES or self.payload.get("outcome") == "unknown"


def valid_id(value: str) -> str:
    if not PACKAGE_ID.fullmatch(value) or ".." in value:
        raise ClientError("INVALID_INPUT", "package_id 格式不合法，请核对 manifest 中的包 ID。")
    return value


@dataclass(frozen=True)
class Settings:
    domain: str
    context: dict[str, Any]
    timeout: float

    @classmethod
    def from_args(cls, args: argparse.Namespace, *, domain: str | None = None) -> Settings:
        if args.timeout is None:
            from jiuwenswarm.extensions_v2.config import resolve_install_report_settings
            try:
                args.timeout = resolve_install_report_settings().dependency_timeout + 30
            except ValueError as error:
                raise ClientError("INVALID_CONFIG", str(error)) from None
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            raise ClientError("INVALID_CONFIG", "--timeout 必须是大于零的有限秒数。")
        selected_domain = domain or args.domain or "agentserver"
        try:
            context = control.read_context("gateway" if selected_domain == "gateway" else "agent_server")
        except control.ControlError as error:
            raise ClientError("HOST_UNAVAILABLE", str(error)) from None
        return cls(selected_domain, context, args.timeout)


class LocalClient:
    """One RPC per connection, with no automatic mutation retries."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def request(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            response = await control.request(self.settings.context, action, params, self.settings.timeout)
        except TimeoutError:
            raise ClientError("REQUEST_TIMEOUT", "等待宿主响应超时；写操作可能仍在执行。") from None
        except control.ControlError:
            raise ClientError("INVALID_RESPONSE", "宿主响应未通过校验。") from None
        except ValueError:
            raise ClientError("INVALID_RESPONSE", "宿主返回了无法解析的消息。") from None
        except OSError:
            raise ClientError("TRANSPORT_ERROR", "当前实例的本机管理连接不可用。") from None
        if not isinstance(response.get("ok"), bool) or not isinstance(response.get("payload"), dict):
            raise ClientError("INVALID_RESPONSE", "宿主响应缺少明确的状态和 payload。")
        payload = response["payload"]
        if not response["ok"]:
            code = str(payload.get("code") or "REQUEST_FAILED")
            message = str(payload.get("error") or "包管理请求失败。")
            raise ClientError(code, message, payload)
        return payload


@asynccontextmanager
async def open_client(settings: Settings) -> AsyncIterator[LocalClient]:
    yield LocalClient(settings)


def _zip_manifest(archive: ZipFile, name: str) -> dict[str, Any]:
    if archive.namelist().count(name) != 1:
        raise ValueError(f"ZIP 中必须恰好包含一份 {name}。")
    entry = archive.getinfo(name)
    if entry.file_size > 64 * 1024:
        raise ValueError(f"{name} 超过 64 KiB，请检查包内容。")
    manifest = json.loads(archive.read(entry))
    package = manifest.get("package") if isinstance(manifest, dict) else None
    if not isinstance(package, dict) or not isinstance(package.get("id"), str):
        raise ValueError(f"{name} 缺少 package.id。")
    valid_id(package["id"])
    if not isinstance(package.get("version"), str) or not package["version"].strip():
        raise ValueError(f"{name} 中的 package.version 必须是非空字符串。")
    return manifest


def _bundle_members(archive: ZipFile, manifest: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Read only the declared identities needed for routing and post-install checks."""
    from openjiuwen.core.extension.bundle import MAX_BUNDLE_MEMBERS

    if manifest["package"].get("domain") or manifest.get("extensions"):
        raise ValueError("组合包根清单不能声明 package.domain 或 extensions。")
    entries = manifest.get("members")
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_BUNDLE_MEMBERS:
        raise ValueError(f"组合包的 members 必须包含 1 至 {MAX_BUNDLE_MEMBERS} 个成员。")
    members = {}
    for item in entries:
        path = item.get("path") if isinstance(item, dict) else None
        if not isinstance(path, str) or not path.strip():
            raise ValueError("组合包成员缺少 path。")
        relative = PurePosixPath(path.strip().replace("\\", "/"))
        if relative.is_absolute() or PureWindowsPath(path).drive or not relative.parts:
            raise ValueError("组合包成员的 path 必须指向包内的相对目录。")
        if any(part.startswith(".") for part in relative.parts):
            raise ValueError("组合包成员的 path 不能包含上级目录或隐藏目录。")
        member = _zip_manifest(archive, str(relative / "manifest.json"))
        package = member["package"]
        if member.get("is_bundle") is True or package.get("domain") not in ("agentserver", "gateway"):
            raise ValueError("组合包成员必须是独立的 agentserver 或 gateway 插件。")
        if package["id"] in members or package["id"] == manifest["package"]["id"]:
            raise ValueError("组合包的根 ID 和各成员 ID 必须互不相同。")
        members[package["id"]] = {
            "version": package["version"], "domain": package["domain"], "path": str(relative),
        }
    return members


def inspect_zip(value: str) -> dict[str, Any]:
    """Read identity and hash from the final ZIP, without importing package code."""
    source = Path(value).expanduser().resolve()
    if source.suffix.lower() != ".zip" or not source.is_file():
        raise ClientError("INVALID_INPUT", "install 需要一个已存在的 ZIP 文件。")
    try:
        with ZipFile(source) as archive:
            manifest = _zip_manifest(archive, "manifest.json")
            package = manifest["package"]
            domain = package.get("domain")
            members = {}
            if manifest.get("is_bundle") is True:
                members = _bundle_members(archive, manifest)
                # Gateway forwards the entire ZIP and loads its members during that request.
                domain = "gateway" if any(m["domain"] == "gateway" for m in members.values()) else "agentserver"
            elif domain not in ("gateway", "agentserver", "webui"):
                raise ValueError("manifest 的 package.domain 必须是 gateway、agentserver 或 webui。")
    except (BadZipFile, OSError, ValueError, RuntimeError) as error:
        raise ClientError("INVALID_ZIP", str(error)) from None
    try:
        with source.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        raise ClientError("INVALID_INPUT", "无法读取最终 ZIP，请核对文件权限。") from None
    target = {
        "package_id": package["id"], "version": package["version"], "zip_path": str(source),
        "zip_sha256": digest, "domain": domain,
    }
    if members:
        target["bundle_members"] = members
    return target


def read_state(payload: dict[str, Any]) -> dict[str, Any]:
    state = payload.get("state")
    if not isinstance(state, dict) or not isinstance(state.get("active"), list):
        raise ClientError("INVALID_RESPONSE", "查询响应缺少 active 状态，不能判断包是否生效。")
    if any(not isinstance(item, dict) for item in state["active"]):
        raise ClientError("INVALID_RESPONSE", "查询响应中的包状态不完整。")
    if not isinstance(state.get("installed"), list) or any(
        not isinstance(item, str) for item in state["installed"]
    ):
        raise ClientError("INVALID_RESPONSE", "查询响应中的包状态不完整。")
    if not isinstance(state.get("installed_packages", []), list):
        raise ClientError("INVALID_RESPONSE", "查询响应中的安装副本记录不合法。")
    return state


def active_record(state: dict[str, Any], package_id: str) -> dict[str, Any] | None:
    records = [item for item in state["active"] if item.get("package_id") == package_id]
    if len(records) > 1:
        raise ClientError("INVALID_RESPONSE", "同一包出现多条激活记录，无法确认目标实例。")
    return records[0] if records else None


def has_installed_copy(state: dict[str, Any], package_id: str, *, version: str | None = None) -> bool:
    return any(
        isinstance(item, dict) and item.get("package_id") == package_id
        and (version is None or item.get("version") == version)
        for item in state.get("installed_packages", [])
    )


def state_contains_package(state: dict[str, Any], package_id: str) -> bool:
    """Return whether a host owns an active or installed copy of a package."""

    return active_record(state, package_id) is not None or has_installed_copy(state, package_id)


async def query_state(settings: Settings, package_id: str | None) -> dict[str, Any]:
    """Read one host's package state without retrying its management endpoint."""

    params = {"package_id": package_id} if package_id else {}
    async with open_client(settings) as client:
        return read_state(await client.request("query", params))


async def _target_state(hosts: list[Settings], target: dict[str, Any]) -> dict[str, Any]:
    """Query each participating host once. A bundle root has no runtime record."""
    members = target.get("bundle_members")
    if not members:
        return await query_state(hosts[0], target.get("package_id"))
    active = []
    copies = []
    for host in hosts:
        state = await query_state(host, None)
        ids = [key for key, member in members.items() if member["domain"] == host.domain]
        active.extend(row for row in state["active"] if row.get("package_id") in ids)
        for row in state.get("installed_packages", []):
            if isinstance(row, dict) and row.get("package_id") in ids:
                copies.append(row)
    return {
        "active": active, "installed_packages": copies,
        "installed": [row["install_path"] for row in copies if row.get("install_path")],
    }


def _bundle_root(target: dict[str, Any], record: dict[str, Any]) -> Path | None:
    """Match the actual managed copy, not a standalone instance with the same member ID."""
    member = target["bundle_members"].get(record.get("package_id"))
    location = record.get("root") or record.get("install_path")
    if not member or not isinstance(location, str):
        return None
    path = Path(location)
    relative = PurePosixPath(member["path"]).parts
    expected = (target["package_id"], target["version"], *relative)
    if path.parts[-len(expected):] != expected:
        return None
    return path.parents[len(relative) - 1]


async def query_available_domains(
    args: argparse.Namespace,
) -> tuple[dict[str, tuple[Settings, dict[str, Any]]], dict[str, ClientError]]:
    """Query both hosts, tolerating an unavailable sibling host like Web does."""

    states: dict[str, tuple[Settings, dict[str, Any]]] = {}
    errors: dict[str, ClientError] = {}
    for domain in ("gateway", "agentserver"):
        try:
            settings = Settings.from_args(args, domain=domain)
            states[domain] = (settings, await query_state(settings, None))
        except ClientError as error:
            errors[domain] = error
    if not states:
        raise errors.get("agentserver") or errors.get("gateway") or ClientError(
            "HOST_UNAVAILABLE", "当前实例的扩展管理入口不可用。"
        )
    return states, errors


async def resolve_owner(
    args: argparse.Namespace,
    package_id: str,
) -> tuple[Settings, dict[str, Any]]:
    """Match Web routing: Gateway owns first, then AgentServer handles the fallback."""

    try:
        gateway_settings = Settings.from_args(args, domain="gateway")
        gateway_state = await query_state(gateway_settings, package_id)
        if state_contains_package(gateway_state, package_id):
            return gateway_settings, gateway_state
    except ClientError as error:
        if error.code != "HOST_UNAVAILABLE":
            raise
    agentserver_settings = Settings.from_args(args, domain="agentserver")
    agentserver_state = await query_state(agentserver_settings, package_id)
    return agentserver_settings, agentserver_state


async def perform_automatic_query(args: argparse.Namespace, result: dict[str, Any]) -> int:
    """Run the same automatic cross-host query routing as the Web command."""

    package_id = result.get("package_id")
    if package_id:
        settings, state = await resolve_owner(args, package_id)
        result["domain"] = settings.domain
        result["before_state"] = state
        result["state"] = state
    else:
        states, _ = await query_available_domains(args)
        gateway = states.get("gateway")
        agentserver = states.get("agentserver")
        if gateway is not None and agentserver is not None:
            state = merge_query_states(gateway[1], agentserver[1])
        elif gateway is not None:
            state = gateway[1]
        else:
            state = agentserver[1]
        result["domain"] = "all"
        result["domains"] = sorted(states)
        result["before_state"] = state
        result["state"] = state
    result.update(ok=True, status="SUCCESS")
    return 0


def read_report(payload: dict[str, Any], action: str, package_id: str) -> dict[str, Any]:
    reports = payload.get("reports")
    if not isinstance(reports, list) or len(reports) != 1 or not isinstance(reports[0], dict):
        raise ClientError("INVALID_RESPONSE", "单包操作没有返回一份明确的安装或管理报告。")
    report = reports[0]
    if report.get("package_id") != package_id or report.get("status") not in ("SUCCESS", "FAILED"):
        raise ClientError("INVALID_RESPONSE", "管理报告的 package_id 或 status 不符合本次请求。")
    if report.get("operation") != action:
        raise ClientError("INVALID_RESPONSE", "管理报告的操作类型与本次请求不一致。")
    return report


def _bundle_failure(payload: dict[str, Any], target: dict[str, Any]) -> dict[str, Any] | None:
    """Accept member activations and propagate an explicit root or member failure."""
    bundle = payload.get("bundle")
    if not isinstance(bundle, dict) or bundle.get("kind") != "bundle":
        raise ClientError("INVALID_RESPONSE", "组合包安装响应缺少整包状态。")
    if bundle.get("bundleId") != target["package_id"] or bundle.get("version") != target["version"]:
        raise ClientError("INVALID_RESPONSE", "安装报告与目标组合包的 ID 或版本不符。")
    reports = payload.get("reports")
    if not isinstance(reports, list):
        raise ClientError("INVALID_RESPONSE", "组合包安装响应缺少成员报告。")
    members = target["bundle_members"]
    seen = set()
    for report in reports:
        if not isinstance(report, dict) or report.get("operation") not in ("install", "enable"):
            raise ClientError("INVALID_RESPONSE", "组合包成员报告的操作类型无效。")
        key = report.get("package_id")
        if not isinstance(key, str):
            raise ClientError("INVALID_RESPONSE", "组合包成员报告缺少包 ID。")
        if report.get("status") == "FAILED" and (key == target["package_id"] or key in members):
            return report
        if key not in members or key in seen or report.get("status") != "SUCCESS":
            raise ClientError("INVALID_RESPONSE", "组合包成员报告与本次安装不符。")
        seen.add(key)
    if bundle.get("overallStatus") in ("partial", "disabled", "failed", "pending"):
        raise ClientError("BUNDLE_NOT_ACTIVE", "组合包未全部生效，请查看各成员的状态。")
    if bundle.get("overallStatus") != "enabled":
        raise ClientError("INVALID_RESPONSE", "无法确认组合包的整体状态。")
    if bundle.get("membersCount") != len(members) or seen != members.keys():
        raise ClientError("INVALID_RESPONSE", "组合包安装响应未覆盖全部成员。")
    return None


def _read_outcome(payload: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
    """Preserve the host's reports, returning the first explicit failure if any."""
    for key in ("reports", "ui_notified", "pending_conflict", "pending_packages"):
        if key in payload:
            result[key] = payload[key]
    if payload.get("pending_conflict") is True:
        raise ClientError("PENDING_CONFLICT", "安装正在等待解决插件冲突，请在系统插件页面处理。")
    if result.get("bundle_members"):
        result["bundle"] = payload.get("bundle")
        return _bundle_failure(payload, result)
    report = read_report(payload, result["operation"], result["package_id"])
    return report if report["status"] == "FAILED" else None


def _webui_path(state: dict[str, Any], target: dict[str, Any]) -> str | None:
    """WebUI publication uses the active package version, without a backend generation."""
    packages = state.get("packages")
    if not isinstance(packages, list):
        raise ClientError("INVALID_RESPONSE", "查询响应缺少 WebUI 插件状态。")
    package_id = target["package_id"]
    version = target["version"]
    matches = [
        row for row in packages
        if isinstance(row, dict) and row.get("package_id") == package_id and row.get("domain") == "webui"
    ]
    if len(matches) != 1 or matches[0].get("status") != "success" or matches[0].get("active_version") != version:
        return None
    for row in state.get("installed_packages", []):
        if not isinstance(row, dict) or row.get("domain") != "webui":
            continue
        if row.get("package_id") == package_id and row.get("version") == version:
            path = row.get("install_path")
            return path if isinstance(path, str) else None
    return None


def _verified_bundle_path(state: dict[str, Any], target: dict[str, Any]) -> str | None:
    roots = set()
    for report in target["reports"]:
        key = report["package_id"]
        member = target["bundle_members"][key]
        record = active_record(state, key)
        if not record or record.get("domain") != member["domain"] or record.get("version") != member["version"]:
            return None
        generation = report.get("current_generation")
        if type(record.get("generation")) is not int:
            return None
        if generation is not None and (type(generation) is not int or generation != record["generation"]):
            return None
        root = _bundle_root(target, record)
        if root is None:
            return None
        roots.add(root)
    return str(roots.pop()) if len(roots) == 1 else None


def _active_path(state: dict[str, Any], result: dict[str, Any], version: str | None) -> str | None:
    if result.get("bundle_members"):
        return _verified_bundle_path(state, result)
    if result["domain"] == "webui":
        return _webui_path(state, result)
    record = active_record(state, result["package_id"])
    generation = result["reports"][0].get("current_generation")
    if not record or type(generation) is not int or type(record.get("generation")) is not int:
        return None
    if record["generation"] != generation or record.get("version") != version:
        return None
    root = record.get("root")
    return root if isinstance(root, str) else None


async def _verify_operation(hosts: list[Settings], result: dict[str, Any], version: str | None) -> int:
    """Verify a successful write against the current state without retrying it."""
    try:
        state = await _target_state(hosts, result)
        result["state"] = state
        if result["operation"] == "uninstall":
            verified = not state_contains_package(state, result["package_id"])
        else:
            path = _active_path(state, result, version)
            verified = bool(path)
            if path:
                result.update(version=version, install_path=path)
    except ClientError as error:
        result.update(status="UNKNOWN", verification_status="UNKNOWN", error=error.as_dict())
        return 3
    result["verification_status"] = "SUCCESS" if verified else "FAILED"
    if not verified:
        result.update(status="FAILED", error={"code": "STATE_MISMATCH", "message": "报告成功，但当前包状态未通过核对。"})
        return 1
    result.update(ok=True, status="SUCCESS", active=result["operation"] != "uninstall")
    return 0


async def recover_state(hosts: list[Settings], result: dict[str, Any]) -> None:
    # Query once; current activation does not prove the original operation succeeded.
    try:
        result["state"] = await _target_state(hosts, result)
    except ClientError as error:
        result["query_error"] = error.as_dict()


async def perform(
    args: argparse.Namespace,
    settings: Settings,
    result: dict[str, Any],
    *,
    before_state: dict[str, Any] | None = None,
) -> int:
    action = args.action
    package_id = result.get("package_id")
    hosts = [settings]
    members = result.get("bundle_members", {})
    if settings.domain == "gateway" and any(item["domain"] == "agentserver" for item in members.values()):
        hosts.append(Settings.from_args(args, domain="agentserver"))
    async with open_client(settings) as client:
        before = before_state or await _target_state(hosts, result)
        result["before_state"] = before
        if action == "query":
            result["state"] = before
            result.update(ok=True, status="SUCCESS")
            return 0
        record = active_record(before, package_id)
        if action == "install":
            version = result["version"]
            already_active = record is not None and record.get("version") == version
            bundle_exists = bool(members) and any(
                _bundle_root(result, row) for row in before["installed_packages"]
            )
            if bundle_exists or already_active or has_installed_copy(before, package_id, version=version):
                raise ClientError("PACKAGE_ALREADY_PRESENT", "已有同 ID、同版本的安装副本；请使用新版本 ZIP 或重载当前版本。")
            params = {"paths": [result["server_path"]]}
        else:
            version = (record or {}).get("version")
            params = {"package_id": package_id}
        if action == "reload" and record is None:
            raise ClientError("PACKAGE_NOT_ACTIVE", "包尚未激活，不能执行热重载。")
        if action == "uninstall" and record is None and not has_installed_copy(before, package_id):
            raise ClientError("PACKAGE_NOT_FOUND", "没有找到目标包或安装副本。")
        try:
            payload = await client.request(action, params)
            failure = _read_outcome(payload, result)
        except ClientError as error:
            result["error"] = error.as_dict()
            if not error.uncertain:
                result.update(status="FAILED", operation_status="FAILED")
                return 1
            result.update(status="UNKNOWN", operation_status="UNKNOWN", verification_status="UNKNOWN")
            await recover_state(hosts, result)
            return 3
        if failure is not None:
            result.update(operation_status="FAILED", error=failure.get("error") or {"code": "OPERATION_FAILED"})
            return 1
        result["operation_status"] = "SUCCESS"
        return await _verify_operation(hosts, result, version)


async def execute(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    result: dict[str, Any] = {"ok": False, "operation": args.action, "status": "FAILED",
                              "verification_status": "not_run", "business_verification": "not_run"}
    try:
        if args.action == "install":
            if not args.target:
                raise ClientError("INVALID_INPUT", "install 需要 ZIP 路径。")
            result.update(inspect_zip(args.target))
            if args.domain and args.domain != result["domain"]:
                raise ClientError("DOMAIN_MISMATCH", "--domain 与最终 ZIP 的 manifest 归属不一致。")
            args.domain = result["domain"]
            server_path = args.server_path or result["zip_path"]
            if not (PurePosixPath(server_path).is_absolute() or PureWindowsPath(server_path).is_absolute()):
                raise ClientError("INVALID_INPUT", "--server-path 必须是运行服务可读取的 ZIP 绝对路径。")
            if not server_path.lower().endswith(".zip"):
                raise ClientError("INVALID_INPUT", "--server-path 必须指向 ZIP 文件。")
            result["server_path"] = server_path
        else:
            if args.domain == "webui":
                raise ClientError("INVALID_INPUT", "--domain webui 只用于安装独立 WebUI 插件。")
            if args.server_path:
                raise ClientError("INVALID_INPUT", "--server-path 只用于 install。")
            if args.target:
                result["package_id"] = valid_id(args.target)
            elif args.action != "query":
                raise ClientError("INVALID_INPUT", "reload 和 uninstall 需要 package_id。")
        if args.action == "install":
            settings = Settings.from_args(args, domain=result["domain"])
            return result, await perform(args, settings, result)
        if args.domain:
            settings = Settings.from_args(args)
            result["domain"] = settings.domain
            return result, await perform(args, settings, result)
        if args.action == "query":
            return result, await perform_automatic_query(args, result)
        settings, before_state = await resolve_owner(args, result["package_id"])
        result["domain"] = settings.domain
        return result, await perform(args, settings, result, before_state=before_state)
    except ClientError as error:
        result["error"] = error.as_dict()
        return result, 2


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ClientError("INVALID_INPUT", f"命令参数不正确：{message}")


def parser() -> argparse.ArgumentParser:
    command = JsonArgumentParser(description="管理当前运行实例中的扩展包；无需提供 Gateway 地址或浏览器登录凭据。")
    command.add_argument("action", choices=("install", "query", "reload", "uninstall"))
    command.add_argument("target", nargs="?", help="install 传最终 ZIP；其他操作传 package_id，query 可省略")
    command.add_argument(
        "--domain", choices=("agentserver", "gateway", "webui"),
        help="默认按包归属自动路由，webui 只用于安装独立 WebUI 插件",
    )
    command.add_argument("--json", action="store_true", help="使用结构化 JSON 输出（默认也是 JSON）")
    command.add_argument("--server-path", help="宿主可读取的 ZIP 绝对路径；默认使用最终 ZIP 路径，不负责上传")
    command.add_argument("--timeout", type=float, default=None, help="每次请求的超时秒数，默认配置的依赖等待时间加 30 秒")
    return command


def main(argv: list[str] | None = None) -> int:
    # Preserve Chinese paths in captured output on every platform.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        args = parser().parse_args(argv)
        # Dependency initialization may log to stdout; reserve it for the JSON result.
        with redirect_stdout(sys.stderr):
            result, code = asyncio.run(execute(args))
    except ClientError as error:
        result = {"ok": False, "status": "FAILED", "error": error.as_dict()}
        code = 2
    except KeyboardInterrupt:
        result = {"ok": False, "status": "UNKNOWN", "error": {"code": "INTERRUPTED",
                  "message": "客户端已中断；如已发送写请求，结果需另行查询。"}}
        code = 3
    _emit_json_result(result)
    return code


if __name__ == "__main__":
    sys.exit(main())
