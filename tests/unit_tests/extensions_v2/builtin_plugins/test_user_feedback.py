# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the real loader and WebUI chain of the built-in feedback plugin.

Only the transport and the cloud HTTP endpoint are replaced. The Core loader,
AgentServer facade, WebUI runtime, handlers and the plugin's own submission
code all run for real, against the package directory shipped with the host.
"""

from __future__ import annotations

import asyncio
import email.parser
import email.policy
import gzip
import json
import sys
import threading
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import jiuwenswarm
import pytest
import pytest_asyncio
from openjiuwen.core.events import Event, ExtensionEventBus, HandlerLevel, SessionContext

from jiuwenswarm.common import paths
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types import session_turn_failure
from jiuwenswarm.extensions_v2.event_types.session_turn_failure import (
    SESSION_TURN_FAILED_EVENT,
    SessionTurnFailure,
    register_session_turn_failure_event,
)
from jiuwenswarm.extensions_v2.management import ExtensionManager
from jiuwenswarm.extensions_v2.webui.constants import FRAME_CLEAR, FRAME_RENDER, SlotScope, WebUIEvent
from jiuwenswarm.extensions_v2.webui.contributions import WebUICatalogService
from jiuwenswarm.extensions_v2.webui.models import RenderTarget, UiActionInput, UiActionOutput
from jiuwenswarm.extensions_v2.webui.runtime import WebUIRuntime
from jiuwenswarm.extensions_v2.webui.transport import RenderTransport
from jiuwenswarm.runtime.events import RuntimeEvent
from jiuwenswarm.server.worker.execution_requests import ExecutionRequests

PACKAGE_ID = "jiuwenswarm.user-feedback"
SLOT_ID = "application.sidebar.footer"
INSTANCE_KEY = "feedback.main"
CONNECTION = "conn-1"
SUCCESS_TEXT = "感谢您的反馈，已收到"
# The directory the host ships as a built-in system plugin.
PACKAGE_DIR = Path(jiuwenswarm.__file__).resolve().parent / "resources" / "builtin_extension_pks" / "user-feedback"
# Stamped at run time: the plugin only uploads records from the last 12 hours.
LOG_LINE = datetime.now().strftime("%Y-%m-%d %H:%M:%S").encode() + b".000 INFO agent log line for the test"


class RecordingPush:
    """Only transport is replaced; loader, handlers, Ops and rendering stay real."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.available = True

    async def send_push(self, message: dict[str, Any]) -> bool:
        if not self.available:
            return False
        self.messages.append(message)
        return True


@dataclass
class Host:
    manager: ExtensionManager
    runtime: WebUIRuntime
    push: RecordingPush
    bus: ExtensionEventBus


@pytest_asyncio.fixture(name="host")
async def host_fixture(tmp_path: Path) -> AsyncIterator[Host]:
    # Only the pytest temporary directory is written; the user's ~/.jiuwenswarm
    # installation area is never read or changed.
    bus = ExtensionEventBus()
    # The host registers the turn-failure event before plugins activate.
    register_session_turn_failure_event(bus)
    manager = ExtensionManager(tmp_path / "install", report_path=tmp_path / "report.yaml")
    push = RecordingPush()
    runtime = WebUIRuntime(
        bus=bus,
        transport=RenderTransport(push=push),
        catalog=WebUICatalogService(manager.active_packages),
    )
    manager.set_inactive_callback(runtime.drop_package)
    await manager.init(bus, host_event_types=runtime.register_event_types, host_handlers=runtime.register_handlers)
    try:
        yield Host(manager, runtime, push, bus)
    finally:
        await manager.shutdown()


@pytest.fixture(name="workspace")
def workspace_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A temporary host workspace: the plugin stores its state under it."""

    home = tmp_path / "home"
    (home / "logs").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(paths, "get_user_workspace_dir", lambda: home)
    return home


@dataclass
class CloudRequest:
    body: bytes
    content_type: str


class Cloud:
    """Minimal stand-in for the feedback cloud service."""

    def __init__(self) -> None:
        self.requests: list[CloudRequest] = []
        self.status = 202
        self.body: dict[str, Any] = {"status": "collected", "feedback_id": "fb-1", "duplicate": False}
        self.retry_after: str | None = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - http.server API name
                length = int(self.headers.get("Content-Length", "0"))
                outer.requests.append(CloudRequest(self.rfile.read(length), self.headers.get("Content-Type", "")))
                payload = json.dumps(outer.body).encode("utf-8")
                self.send_response(outer.status)
                if outer.retry_after is not None:
                    self.send_header("Retry-After", outer.retry_after)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - http.server API
                del format, args

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def fields(self, index: int = -1) -> dict[str, list[bytes]]:
        """Return every multipart part of one recorded request, grouped by name."""

        request = self.requests[index]
        message = email.parser.BytesParser(policy=email.policy.default).parsebytes(
            f"Content-Type: {request.content_type}\r\n\r\n".encode("ascii") + request.body
        )
        grouped: dict[str, list[bytes]] = {}
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            grouped.setdefault(name, []).append(part.get_payload(decode=True))
        return grouped

    def attachments(self, index: int = -1) -> list[tuple[str, str, str | None, bytes]]:
        """Return ``(field, filename, content_type, payload)`` for each file part."""

        request = self.requests[index]
        message = email.parser.BytesParser(policy=email.policy.default).parsebytes(
            f"Content-Type: {request.content_type}\r\n\r\n".encode("ascii") + request.body
        )
        return [
            (
                part.get_param("name", header="content-disposition"),
                part.get_filename() or "",
                part.get_content_type(),
                part.get_payload(decode=True),
            )
            for part in message.iter_parts()
            if part.get_filename() is not None
        ]


@pytest.fixture(name="cloud")
def cloud_fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Cloud]:
    cloud = Cloud()
    cloud._thread.start()  # noqa: SLF001 - test-owned server thread
    home = tmp_path / "home"
    (home / "logs").mkdir(parents=True, exist_ok=True)
    # The plugin reads logs and stores its device id under the host workspace.
    monkeypatch.setattr(paths, "get_user_workspace_dir", lambda: home)
    monkeypatch.setenv("FEEDBACK_API_BASE_URL", cloud.base_url)
    try:
        yield cloud
    finally:
        cloud._server.shutdown()  # noqa: SLF001 - test-owned server
        cloud._server.server_close()


async def install(host: Host, tmp_path: Path) -> None:
    # Install the shipped directory itself, as the host does for built-in plugins.
    reports = await host.manager.install([PACKAGE_DIR])
    assert len(reports) == 1 and reports[0].status == "SUCCESS", reports
    assert any(item.package_id == PACKAGE_ID for item in host.manager.active_packages())
    assert host.runtime.catalog().current().allows_slot(SLOT_ID)


def target(connection: str = CONNECTION, **extra: Any) -> RenderTarget:
    return RenderTarget("", SLOT_ID, scope=SlotScope.APPLICATION.value, connection_id=connection, **extra)


async def ready(host: Host, connection: str = CONNECTION) -> UiActionOutput | None:
    # Reuses the existing upstream entry; this trigger exists in tests only.
    return await host.runtime.dispatch(
        UiActionInput(WebUIEvent.READY.value, target(connection)),
        user_id="tester",
        connection_id=connection,
    )


def frames(host: Host) -> list[dict[str, Any]]:
    return [message["payload"] for message in host.push.messages if message["payload"]["event_type"] == FRAME_RENDER]


def last(host: Host) -> dict[str, Any]:
    """The newest frame of the sidebar entry, where the dialog lives."""

    entry_frames = [frame for frame in frames(host) if frame["target"].get("slot_id") == SLOT_ID]
    return entry_frames[-1]


def find(host: Host, component: str, where: Any = None) -> tuple[str, dict[str, Any]]:
    """Return the node key and payload of the first node matching a predicate."""

    queue: list[tuple[str, dict[str, Any]]] = [("0", last(host)["root"])]
    while queue:
        key, node = queue.pop(0)
        if node["component"] == component and (where is None or where(node)):
            return key, node
        queue.extend((f"{key}.{index}", child) for index, child in enumerate(node.get("children", [])))
    raise AssertionError(f"{component} is not rendered")


def click_action(action: str) -> Any:
    return lambda node: node.get("events", {}).get("ui.click", {}).get("id") == action


async def click(host: Host, action: str, data: dict[str, Any] | None = None) -> UiActionOutput | None:
    key, _node = find(host, "Button", click_action(action))
    payload = {"node_key": key, "revision": last(host)["revision"], "action_id": action, "args": {}, "data": data or {}}
    return await host.runtime.dispatch(
        UiActionInput(WebUIEvent.CLICK.value, target(package_id=PACKAGE_ID, instance_key=INSTANCE_KEY), payload),
        user_id="tester",
        connection_id=CONNECTION,
    )


async def cancel(host: Host) -> UiActionOutput | None:
    key, _node = find(host, "Modal")
    payload = {"node_key": key, "revision": last(host)["revision"], "action_id": "close", "args": {}, "data": {}}
    return await host.runtime.dispatch(
        UiActionInput(WebUIEvent.CANCEL.value, target(package_id=PACKAGE_ID, instance_key=INSTANCE_KEY), payload),
        user_id="tester",
        connection_id=CONNECTION,
    )


def text_values(host: Host) -> list[str]:
    """Return every Chinese text currently rendered in the dialog."""

    found: list[str] = []
    queue = [last(host)["root"]]
    while queue:
        node = queue.pop(0)
        value = node.get("props", {}).get("value")
        if isinstance(value, dict) and isinstance(value.get("zh"), str):
            found.append(value["zh"])
        queue.extend(node.get("children", []))
    return found


def field_names(host: Host) -> list[str]:
    names: list[str] = []
    queue = [last(host)["root"]]
    while queue:
        node = queue.pop(0)
        if node["component"] == "Form.Item":
            names.append(node["props"]["name"])
        queue.extend(node.get("children", []))
    return names


async def open_bug_form(host: Host) -> None:
    assert (await ready(host)).accepted
    assert (await click(host, "open")).accepted
    assert (await click(host, "pick.bug")).accepted


@pytest.mark.asyncio
async def test_install_renders_sidebar_entry_and_closed_dialog(host: Host, tmp_path: Path) -> None:
    await install(host, tmp_path)
    receipt = await ready(host)
    assert receipt is not None and receipt.accepted
    frame = last(host)
    assert frame["root"]["component"] == "Box"
    assert frame["target"]["package_id"] == PACKAGE_ID
    _key, entry = find(host, "Button", click_action("open"))
    # The icon rail is narrow: the entry is an icon button named for assistive
    # technology, with its label below instead of beside the icon.
    assert "value" not in entry["props"]
    assert entry["props"]["aria-label"] == {"zh": "反馈", "en": "Feedback"}
    assert entry["props"]["icon"] == "message-square"
    _key, label = find(host, "Text", lambda node: node["props"].get("value") == {"zh": "反馈", "en": "Feedback"})
    assert label["props"]["ellipsis"] is True
    assert "反馈" in text_values(host)
    _key, modal = find(host, "Modal")
    assert modal["props"]["open"] is False


@pytest.mark.asyncio
async def test_the_entry_is_laid_out_for_the_narrow_icon_rail(host: Host, tmp_path: Path) -> None:
    await install(host, tmp_path)
    await ready(host)
    root = last(host)["root"]
    # Icon above a short label, like the rail's own items: a label next to the
    # icon is wider than the rail in English and was cut off.
    entry = next(child for child in root["children"] if child["component"] == "Box")
    assert entry["props"] == {"direction": "column", "align": "center", "gap": "none"}
    icon, label = entry["children"]
    assert icon["component"] == "Button" and icon["props"]["size"] == "small"
    assert label["component"] == "Text" and label["props"]["size"] == "small"


def test_a_closed_dialog_keeps_neither_description_nor_contact() -> None:
    state = _loaded_module("extension").ViewState(
        open=True, step="bug", values={"description": "it failed", "contact": "user@example.com"}, busy=True,
    )
    _loaded_module("extension")._close_dialog(state)
    assert state.open is False
    assert state.values == {} and state.failure is None
    # A submission that was on its way belongs to the dialog just closed.
    assert state.busy is False and state.generation == 1


def test_dialogs_left_idle_are_forgotten() -> None:
    module = _loaded_module("extension")
    now = [1000.0]
    states = module.DialogStates(clock=lambda: now[0])
    typed = states.get("conn-1")
    typed.values["contact"] = "user@example.com"
    # Used again at the idle limit: the same dialog answers.
    now[0] += module.STATE_IDLE_SECONDS
    assert states.get("conn-1") is typed
    # Left idle past the limit, it is dropped with what was typed into it.
    now[0] += module.STATE_IDLE_SECONDS + 1
    assert states.get("conn-2").values == {}
    assert len(states) == 1


@pytest.mark.asyncio
async def test_unmatched_slot_is_left_to_other_plugins(host: Host, tmp_path: Path) -> None:
    await install(host, tmp_path)
    other = RenderTarget("", "application.settings", scope=SlotScope.APPLICATION.value, connection_id=CONNECTION)
    receipt = await host.runtime.dispatch(
        UiActionInput(WebUIEvent.READY.value, other), user_id="tester", connection_id=CONNECTION
    )
    assert receipt is not None and receipt.accepted
    assert frames(host) == []


@pytest.mark.asyncio
async def test_open_shows_the_type_choice_then_the_matching_form(host: Host, tmp_path: Path) -> None:
    await install(host, tmp_path)
    await ready(host)
    assert (await click(host, "open")).accepted
    _key, modal = find(host, "Modal")
    assert modal["props"]["open"] is True
    find(host, "Button", click_action("pick.feature"))
    find(host, "Button", click_action("pick.bug"))

    assert (await click(host, "pick.feature")).accepted
    assert field_names(host) == ["feature_name", "description", "contact"]
    assert (await click(host, "back")).accepted
    assert (await click(host, "pick.bug")).accepted
    assert field_names(host) == ["description", "attach_logs", "contact"]


@pytest.mark.asyncio
async def test_feature_request_is_sent_without_any_file(host: Host, tmp_path: Path, cloud: Cloud) -> None:
    (paths.get_user_workspace_dir() / "logs" / "agent_server.log").write_bytes(LOG_LINE)
    await install(host, tmp_path)
    await ready(host)
    await click(host, "open")
    await click(host, "pick.feature")
    receipt = await click(
        host,
        "submit",
        {"feature_name": "深色模式", "description": "希望支持跟随系统的深色模式", "contact": ""},
    )
    assert receipt is not None and receipt.accepted
    assert len(cloud.requests) == 1
    parts = cloud.fields()
    assert parts["type"] == [b"feature"]
    assert parts["feature_name"] == ["深色模式".encode("utf-8")]
    assert parts["description"] == ["希望支持跟随系统的深色模式".encode("utf-8")]
    assert parts["client_request_id"] and parts["device_id"] and parts["app_version"]
    assert parts["os_version"] and parts["cpu_arch"]
    assert "logs" not in parts and "contact" not in parts and "include_logs" not in parts
    assert SUCCESS_TEXT in text_values(host)


@pytest.mark.asyncio
async def test_bug_report_sends_recent_logs_unless_the_user_opts_out(host: Host, tmp_path: Path, cloud: Cloud) -> None:
    # Long enough that gzip makes it smaller; the plugin compresses such logs.
    body = b"\n".join(LOG_LINE + b" #%d" % index for index in range(200)) + b"\n"
    # The log sits where the host writes it today, in the server's own directory.
    server_log = paths.get_server_logs_dir() / "agent_server.log"
    server_log.parent.mkdir(parents=True, exist_ok=True)
    server_log.write_bytes(body)
    await install(host, tmp_path)
    await open_bug_form(host)
    values = {"description": "提交任务后页面一直显示加载中", "attach_logs": True, "contact": "user@example.com"}
    assert (await click(host, "submit", values)).accepted
    parts = cloud.fields()
    assert parts["type"] == [b"bug"]
    assert parts["contact"] == [b"user@example.com"]
    # The checkbox state travels with the record, whether or not logs exist.
    assert parts["include_logs"] == [b"true"]
    # Logs travel gzip-compressed to keep the upload short.
    files = [item for item in cloud.attachments() if item[0] == "logs"]
    assert [(name, content_type) for _, name, content_type, _ in files] == [
        ("agent_server.log.gz", "application/gzip")
    ]
    assert gzip.decompress(b"".join(payload for _, _, _, payload in files)) == body

    assert SUCCESS_TEXT in text_values(host)
    assert (await click(host, "close")).accepted
    await open_bug_form(host)
    values["attach_logs"] = False
    assert (await click(host, "submit", values)).accepted
    assert "logs" not in cloud.fields()
    assert cloud.fields()["include_logs"] == [b"false"]


@pytest.mark.asyncio
async def test_only_the_lines_of_the_reported_conversation_are_uploaded(
    host: Host, tmp_path: Path, workspace: Path, cloud: Cloud
) -> None:
    # Tool arguments can quote what the user wrote; the log marks them with their conversation.
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S").encode()
    own = stamp + b'.000 INFO | session_id=sess-1 | Executing tool: tool_search with args: {"query":"mine"}'
    other = stamp + b'.000 INFO | session_id=sess-other | Executing tool: tool_search with args: {"query":"someone else"}'
    nobody = stamp + b".000 INFO | request_returned session_id=None ok=True"
    server_log = paths.get_server_logs_dir() / "agent_server.log"
    server_log.parent.mkdir(parents=True, exist_ok=True)
    server_log.write_bytes(b"\n".join([own, other, nobody]) + b"\n")
    await install(host, tmp_path)
    await ready(host)

    def uploaded() -> bytes:
        # The plugin compresses a log when that makes it smaller.
        return b"\n".join(
            gzip.decompress(payload) if name.endswith(".gz") else payload
            for _field, name, _content_type, payload in cloud.attachments()
        )

    # A report started from the sidebar names no conversation: only its lines go out.
    await open_bug_form(host)
    values = {"description": "提交任务后页面一直显示加载中", "attach_logs": True, "contact": ""}
    assert (await click(host, "submit", values)).accepted
    assert uploaded().splitlines() == [nobody]

    # The report of a failed turn carries the lines of that conversation as well.
    form = await open_form_from_entry(host)
    assert (await click(host, "submit", dict(form["props"]["initialValues"]))).accepted
    assert uploaded().splitlines() == [own, nobody]
    assert b"someone else" not in uploaded()


@pytest.mark.asyncio
async def test_logs_are_uploaded_only_on_an_explicit_agreement(
    host: Host, tmp_path: Path, workspace: Path, cloud: Cloud
) -> None:
    # The switch reports a boolean, and the host rejects a form whose value is
    # not one. So two states reach the plugin: a boolean, and a missing field.
    # Logs carry data from this machine, so a missing field is not an agreement.
    server_log = paths.get_server_logs_dir() / "agent_server.log"
    server_log.parent.mkdir(parents=True, exist_ok=True)
    server_log.write_bytes(LOG_LINE)
    await install(host, tmp_path)
    await ready(host)
    description = "提交任务后页面一直显示加载中"

    # A value of another type is refused by the host before the plugin sees it.
    await open_bug_form(host)
    receipt = await click(host, "submit", {"description": description, "attach_logs": "false", "contact": ""})
    assert not receipt.accepted and receipt.code == "SCHEMA_ERROR"
    assert cloud.requests == []
    await cancel(host)

    # Without the field the logs stay out.
    await open_bug_form(host)
    assert (await click(host, "submit", {"description": description, "contact": ""})).accepted
    assert "logs" not in cloud.fields()
    assert cloud.fields()["include_logs"] == [b"false"]
    await click(host, "close")

    # A true boolean is the explicit agreement.
    await open_bug_form(host)
    assert (await click(host, "submit", {"description": description, "attach_logs": True, "contact": ""})).accepted
    assert [name for field, name, _type, _data in cloud.attachments() if field == "logs"] == ["agent_server.log"]
    assert cloud.fields()["include_logs"] == [b"true"]


@pytest.mark.asyncio
async def test_a_tiny_log_is_sent_uncompressed(host: Host, tmp_path: Path, cloud: Cloud) -> None:
    # gzip makes a single short line larger, so it travels as plain text.
    (paths.get_user_workspace_dir() / "logs" / "agent_server.log").write_bytes(LOG_LINE)
    await install(host, tmp_path)
    await open_bug_form(host)
    values = {"description": "提交任务后页面一直显示加载中", "attach_logs": True, "contact": ""}
    assert (await click(host, "submit", values)).accepted
    files = [item for item in cloud.attachments() if item[0] == "logs"]
    assert [(name, content_type, payload) for _, name, content_type, payload in files] == [
        ("agent_server.log", "text/plain", LOG_LINE)
    ]


@pytest.mark.asyncio
async def test_invalid_values_never_reach_the_cloud(host: Host, tmp_path: Path, cloud: Cloud) -> None:
    await install(host, tmp_path)
    await open_bug_form(host)
    receipt = await click(host, "submit", {"description": "太短", "attach_logs": True, "contact": ""})
    assert receipt is not None and receipt.accepted
    assert cloud.requests == []
    assert "请填写至少 10 个字的内容" in text_values(host)

    receipt = await click(host, "submit", {"description": "x" * 11, "attach_logs": True, "contact": "not-an-email"})
    assert receipt is not None and receipt.accepted
    assert cloud.requests == []
    assert "请填写有效的邮箱地址" in text_values(host)


@pytest.mark.asyncio
async def test_cloud_rejection_is_shown_and_the_typed_text_is_kept(host: Host, tmp_path: Path, cloud: Cloud) -> None:
    cloud.status, cloud.body = 400, {"error": {"code": "contact_required", "message": "contact"}}
    await install(host, tmp_path)
    await open_bug_form(host)
    description = "提交任务后页面一直显示加载中"
    assert (await click(host, "submit", {"description": description, "attach_logs": True, "contact": ""})).accepted
    assert len(cloud.requests) == 1
    assert "反馈服务要求填写联系方式，请填写邮箱后重试。" in text_values(host)
    _key, form = find(host, "Form")
    assert form["props"]["initialValues"]["description"] == description

    cloud.status, cloud.body, cloud.retry_after = 429, {"error": {"code": "rate_limited", "message": "slow"}}, "30"
    assert (await click(host, "submit", {"description": description, "attach_logs": True, "contact": ""})).accepted
    assert any("30 秒" in text for text in text_values(host))


@pytest.mark.asyncio
async def test_cancel_closes_the_dialog(host: Host, tmp_path: Path) -> None:
    await install(host, tmp_path)
    await ready(host)
    await click(host, "open")
    assert (await cancel(host)).accepted
    _key, modal = find(host, "Modal")
    assert modal["props"]["open"] is False


@pytest.mark.asyncio
async def test_each_browser_connection_has_its_own_dialog(host: Host, tmp_path: Path) -> None:
    await install(host, tmp_path)
    await ready(host)
    assert (await ready(host, "conn-2")).accepted
    await click(host, "open")
    open_flags = [frame["root"]["children"][1]["props"]["open"] for frame in frames(host)]
    # conn-1: closed then open; conn-2: still closed.
    assert open_flags == [False, False, True]


@pytest.mark.asyncio
async def test_unconfigured_service_is_reported_without_a_request(host: Host, tmp_path: Path, cloud: Cloud,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FEEDBACK_API_BASE_URL", "ftp://feedback.invalid")
    await install(host, tmp_path)
    await open_bug_form(host)
    values = {"description": "提交任务后页面一直显示加载中", "attach_logs": True, "contact": ""}
    assert (await click(host, "submit", values)).accepted
    assert cloud.requests == []
    assert "反馈服务尚未配置，暂时无法提交。" in text_values(host)


@pytest.mark.asyncio
async def test_a_report_is_not_sent_over_plain_http_to_another_machine(
    host: Host, tmp_path: Path, cloud: Cloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The report carries what the user wrote, the contact address and logs.
    monkeypatch.setenv("FEEDBACK_API_BASE_URL", "http://feedback.invalid")
    await install(host, tmp_path)
    await open_bug_form(host)
    values = {"description": "提交任务后页面一直显示加载中", "attach_logs": True, "contact": ""}
    assert (await click(host, "submit", values)).accepted
    assert cloud.requests == []
    assert "反馈服务地址不是 https，为保护你的数据没有发送。请把地址改为 https 后重试。" in text_values(host)


def test_the_service_address_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    from user_feedback import submitter

    monkeypatch.delenv(submitter.API_BASE_URL_ENV, raising=False)
    assert submitter.resolve_api_base_url() == "https://feedback-openjiuwen.com"
    # https anywhere; plain http only for a trial server on this machine.
    for address in (
        "https://feedback.example.com", "https://feedback.example.com/", "http://localhost:8000",
        "http://127.0.0.1:8000", "http://[::1]:8000",
    ):
        monkeypatch.setenv(submitter.API_BASE_URL_ENV, address)
        assert submitter.resolve_api_base_url() == address.rstrip("/"), address
    for address in ("http://feedback.example.com", "http://192.168.1.10:8000", "ftp://feedback.example.com"):
        monkeypatch.setenv(submitter.API_BASE_URL_ENV, address)
        assert submitter.resolve_api_base_url() == "", address
    monkeypatch.setenv(submitter.API_BASE_URL_ENV, "http://feedback.example.com")
    assert submitter.api_base_url_problem() == "insecure_address"
    monkeypatch.setenv(submitter.API_BASE_URL_ENV, "ftp://feedback.example.com")
    assert submitter.api_base_url_problem() == "not_configured"


@pytest.mark.asyncio
async def test_uninstall_clears_the_dialog_and_the_entry(host: Host, tmp_path: Path) -> None:
    await install(host, tmp_path)
    await ready(host)
    rendered = len(frames(host))
    report = await host.manager.uninstall(PACKAGE_ID)
    assert report.status == "SUCCESS", report
    assert any(message["payload"]["event_type"] == FRAME_CLEAR for message in host.push.messages)
    assert not host.runtime.registry.snapshot()
    assert not host.runtime.catalog().current().items
    assert (await ready(host)).accepted
    assert len(frames(host)) == rendered


TURN_SLOT_ID = "message.error.actions"
ENTRY_TEXT = "提交反馈"
REPORTED_TEXT = "已反馈"


def _failure(**fields: Any) -> SessionTurnFailure:
    values: dict[str, Any] = {"session_id": "sess-1", "request_id": "req-1", "error": "Execution failed"}
    values.update(fields)
    return SessionTurnFailure(**values)


async def fail_turn(host: Host, failure: SessionTurnFailure, *, connection: str | None = CONNECTION) -> Any:
    """Publish a failure the way the request layer does."""

    metadata: dict[str, Any] = {"channel_id": "web"}
    if connection:
        metadata["ws_id"] = connection
    return await host.bus.trigger(
        Event(SESSION_TURN_FAILED_EVENT, failure), SessionContext(session_id=failure.session_id, metadata=metadata)
    )


def turn_target(request_id: str = "req-1") -> RenderTarget:
    """The slot instance inside the error message of one turn."""

    return RenderTarget(
        "sess-1", TURN_SLOT_ID, package_id=PACKAGE_ID, instance_key=request_id, scope=SlotScope.SESSION.value
    )


async def turn_ready(host: Host, request_id: str = "req-1") -> UiActionOutput | None:
    return await host.runtime.dispatch(
        UiActionInput(WebUIEvent.READY.value, turn_target(request_id)), user_id="tester", connection_id=CONNECTION
    )


def turn_frames(host: Host) -> list[dict[str, Any]]:
    """Every frame addressed to the slot inside the error message of a turn."""

    return [
        message["payload"]
        for message in host.push.messages
        if message["payload"].get("target", {}).get("slot_id") == TURN_SLOT_ID
    ]


def _find_in(frame: dict[str, Any], component: str, where: Any = None) -> tuple[str, dict[str, Any]]:
    queue: list[tuple[str, dict[str, Any]]] = [("0", frame["root"])]
    while queue:
        key, node = queue.pop(0)
        if node["component"] == component and (where is None or where(node)):
            return key, node
        queue.extend((f"{key}.{index}", child) for index, child in enumerate(node.get("children", [])))
    raise AssertionError(f"{component} is not rendered")


def _frame_text(frame: dict[str, Any]) -> list[str]:
    found: list[str] = []
    queue = [frame["root"]]
    while queue:
        node = queue.pop(0)
        value = node.get("props", {}).get("value")
        if isinstance(value, dict) and isinstance(value.get("zh"), str):
            found.append(value["zh"])
        queue.extend(node.get("children", []))
    return found


def _rendered_turn_frames(host: Host) -> list[dict[str, Any]]:
    return [frame for frame in turn_frames(host) if frame.get("root")]


async def click_turn(host: Host, action: str, request_id: str = "req-1") -> UiActionOutput | None:
    frame = _rendered_turn_frames(host)[-1]
    key, _node = _find_in(frame, "Button", click_action(action))
    payload = {"node_key": key, "revision": frame["revision"], "action_id": action, "args": {}, "data": {}}
    return await host.runtime.dispatch(
        UiActionInput(WebUIEvent.CLICK.value, turn_target(request_id), payload), user_id="tester", connection_id=CONNECTION
    )


async def open_form_from_entry(host: Host, **fields: Any) -> dict[str, Any]:
    """Fail a turn, use its entry and return the form the dialog then shows."""

    await fail_turn(host, _failure(**fields))
    assert (await click_turn(host, "report.issue")).accepted
    _key, modal = find(host, "Modal")
    assert modal["props"]["open"] is True
    _key, form = find(host, "Form")
    return form


@pytest.mark.asyncio
async def test_the_entry_is_declared_in_the_error_message_actions(
    host: Host, tmp_path: Path, workspace: Path
) -> None:
    """The manifest and the handlers agree on the slot the entry is rendered to."""

    await install(host, tmp_path)
    items = [item for item in host.runtime.catalog().current().items if item.package_id == PACKAGE_ID]
    assert [(item.id, item.slot) for item in items] == [
        ("user-feedback.entry", SLOT_ID), ("user-feedback.turn-prompt", "message.error.actions"),
    ]
    assert host.runtime.catalog().current().allows_target("message.error.actions", PACKAGE_ID)
    # The slot under a reply keeps its own meaning: the plugin declares nothing there.
    assert not host.runtime.catalog().current().allows_target("conversation.turn.footer.actions", PACKAGE_ID)


@pytest.mark.asyncio
async def test_failure_shows_the_entry_in_the_error_message_without_a_dialog(
    host: Host, tmp_path: Path, workspace: Path
) -> None:
    await install(host, tmp_path)
    await ready(host)
    result = await fail_turn(host, _failure(error="Model call failed", code="MODEL_TIMEOUT", raw_error="HTTP 504"))
    # The platform's own result passes through the observing handler.
    assert result is not None and result.accepted is True
    rendered = _rendered_turn_frames(host)
    assert [frame["target"]["instance_key"] for frame in rendered] == ["req-1"]
    assert ENTRY_TEXT in _frame_text(rendered[-1])
    _find_in(rendered[-1], "Button", click_action("report.issue"))
    # The entry has no frame of its own: the web client draws it inside the
    # error bar of the turn, which has a border and a surface already.
    assert "style" not in rendered[-1]["root"]["props"]
    # Nothing is opened without the user asking for it.
    _key, modal = find(host, "Modal")
    assert modal["props"]["open"] is False


@pytest.mark.asyncio
async def test_entry_waits_for_the_turn_to_be_shown(host: Host, tmp_path: Path, workspace: Path) -> None:
    await install(host, tmp_path)
    await ready(host)
    await fail_turn(host, _failure())
    # The entry is placed when the failure is reported, and again each time the
    # place of that turn is shown. The place of another turn gets no entry.
    await turn_ready(host, "req-other")
    await turn_ready(host, "req-1")
    await turn_ready(host, "req-1")
    rendered = _rendered_turn_frames(host)
    assert [frame["target"]["instance_key"] for frame in rendered] == ["req-1", "req-1", "req-1"]
    assert ENTRY_TEXT in _frame_text(rendered[-1])


@pytest.mark.asyncio
async def test_ignored_failures_and_failures_without_a_turn_are_not_offered(
    host: Host, tmp_path: Path, workspace: Path
) -> None:
    await install(host, tmp_path)
    await ready(host)
    await fail_turn(host, _failure(request_id="req-b", background=True))
    await fail_turn(host, _failure(request_id="req-l", code="login_required"))
    await fail_turn(host, _failure(request_id=""))
    assert _rendered_turn_frames(host) == []


@pytest.mark.asyncio
async def test_entry_opens_the_problem_form_with_the_error_already_filled_in(
    host: Host, tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await install(host, tmp_path)
    await ready(host)
    # The description follows the interface language, so the test states it on
    # the copy of the module the installed plugin uses.
    monkeypatch.setattr(_loaded_module("turn_errors"), "resolved_ui_language", lambda: "zh")
    form = await open_form_from_entry(
        host, error="Model call failed: upstream timeout", code="MODEL_TIMEOUT", raw_error="HTTP 504 from upstream"
    )
    # It is the form the sidebar opens for a problem report, not a dialog of its own.
    _key, modal = find(host, "Modal")
    assert modal["props"]["title"] == {"zh": "问题反馈", "en": "Report a problem"}
    assert field_names(host) == ["description", "attach_logs", "contact"]
    description = form["props"]["initialValues"]["description"]
    assert description == (
        "错误信息：Model call failed: upstream timeout\n错误码：MODEL_TIMEOUT\n请求 ID：req-1\n原始错误：HTTP 504 from upstream"
    )
    assert form["props"]["initialValues"]["attach_logs"] is True


@pytest.mark.asyncio
async def test_cancelling_the_form_keeps_the_entry(host: Host, tmp_path: Path, workspace: Path) -> None:
    await install(host, tmp_path)
    await ready(host)
    await open_form_from_entry(host)
    assert (await cancel(host)).accepted
    # The entry stays in the error message, so the form can be opened again.
    assert [frame for frame in turn_frames(host) if not frame.get("root")] == []
    _key, modal = find(host, "Modal")
    assert modal["props"]["open"] is False
    assert (await click_turn(host, "report.issue")).accepted
    _key, modal = find(host, "Modal")
    assert modal["props"]["open"] is True


@pytest.mark.asyncio
async def test_submitting_the_form_marks_the_turn_as_reported(
    host: Host, tmp_path: Path, workspace: Path, cloud: Cloud
) -> None:
    body = b"\n".join(LOG_LINE + b" #%d" % index for index in range(200)) + b"\n"
    server_log = paths.get_server_logs_dir() / "agent_server.log"
    server_log.parent.mkdir(parents=True, exist_ok=True)
    server_log.write_bytes(body)
    await install(host, tmp_path)
    await ready(host)
    form = await open_form_from_entry(host, code="MODEL_TIMEOUT", raw_error="HTTP 504 from upstream")
    values = dict(form["props"]["initialValues"], contact="user@example.com")
    assert (await click(host, "submit", values)).accepted
    parts = cloud.fields()
    assert parts["type"] == [b"bug"]
    assert parts["contact"] == [b"user@example.com"]
    assert parts["include_logs"] == [b"true"]
    sent = b"".join(parts["description"])
    assert b"MODEL_TIMEOUT" in sent and b"req-1" in sent and b"HTTP 504 from upstream" in sent
    assert [item[1] for item in cloud.attachments() if item[0] == "logs"] == ["agent_server.log.gz"]
    assert SUCCESS_TEXT in text_values(host)
    # The entry of the turn now reads 「已反馈」 instead of offering a report.
    rendered = _rendered_turn_frames(host)
    assert REPORTED_TEXT in _frame_text(rendered[-1])
    assert ENTRY_TEXT not in _frame_text(rendered[-1])
    # The same failure is not offered again; showing the turn again keeps the marker.
    count = len(rendered)
    await fail_turn(host, _failure())
    assert len(_rendered_turn_frames(host)) == count
    await turn_ready(host)
    assert REPORTED_TEXT in _frame_text(_rendered_turn_frames(host)[-1])


@pytest.mark.asyncio
async def test_failed_submission_keeps_the_entry(host: Host, tmp_path: Path, workspace: Path, cloud: Cloud) -> None:
    cloud.status, cloud.body = 503, {"error": {"code": "service_unavailable", "message": "later"}}
    await install(host, tmp_path)
    await ready(host)
    form = await open_form_from_entry(host)
    assert (await click(host, "submit", dict(form["props"]["initialValues"]))).accepted
    assert len(cloud.requests) == 1
    # The form stays open with the reason; the entry of the turn is still there.
    _key, modal = find(host, "Modal")
    assert modal["props"]["open"] is True
    assert "反馈服务暂时不可用，请稍后重试。" in text_values(host)
    texts = _frame_text(_rendered_turn_frames(host)[-1])
    assert ENTRY_TEXT in texts and REPORTED_TEXT not in texts


@pytest.mark.asyncio
async def test_the_sidebar_form_does_not_mark_a_failed_turn(
    host: Host, tmp_path: Path, workspace: Path, cloud: Cloud
) -> None:
    await install(host, tmp_path)
    await ready(host)
    await fail_turn(host, _failure())
    # A problem report started from the sidebar is not the report of that turn.
    await open_bug_form(host)
    values = {"description": "提交任务后页面一直显示加载中", "attach_logs": True, "contact": ""}
    assert (await click(host, "submit", values)).accepted
    texts = _frame_text(_rendered_turn_frames(host)[-1])
    assert ENTRY_TEXT in texts and REPORTED_TEXT not in texts


@pytest.mark.asyncio
async def test_the_contact_address_is_never_filled_in_for_the_user(
    host: Host, tmp_path: Path, cloud: Cloud
) -> None:
    # A contact address is given voluntarily each time: whatever was sent before
    # is not brought back into a form.
    await install(host, tmp_path)
    await open_bug_form(host)
    values = {"description": "提交任务后页面一直显示加载中", "attach_logs": True, "contact": "user@example.com"}
    assert (await click(host, "submit", values)).accepted
    assert cloud.fields()["contact"] == [b"user@example.com"]
    await click(host, "close")
    await open_bug_form(host)
    _key, form = find(host, "Form")
    assert "contact" not in form["props"]["initialValues"]
    # The form of a failed turn starts without a contact address as well.
    await cancel(host)
    form = await open_form_from_entry(host)
    assert "contact" not in form["props"]["initialValues"]
    # A form left without a contact address sends none.
    values = dict(form["props"]["initialValues"])
    assert (await click(host, "submit", values)).accepted
    assert "contact" not in cloud.fields()


def test_turn_failure_rules_are_pure(tmp_path: Path) -> None:
    from user_feedback import turn_errors

    failure = turn_errors.parse_turn_failure(_failure(code="E1", raw_error="stack"), session_id="sess-1")
    assert failure is not None and failure.error == "Execution failed" and failure.session_id == "sess-1"
    assert not turn_errors.is_ignored(failure)
    text = turn_errors.prefill_description(failure, language="zh")
    assert text == "错误信息：Execution failed\n错误码：E1\n请求 ID：req-1\n原始错误：stack"
    # The labels follow the interface language; the error texts are left as they are.
    assert (
        turn_errors.prefill_description(failure, language="en")
        == "Error: Execution failed\nError code: E1\nRequest ID: req-1\nRaw error: stack"
    )
    # An unknown language falls back to English.
    assert turn_errors.prefill_description(failure, language="fr").startswith("Error: ")
    assert turn_errors.failure_key(failure) == "req:req-1"
    assert turn_errors.is_ignored(turn_errors.parse_turn_failure({"error": "x", "background": True}))
    assert turn_errors.is_ignored(turn_errors.parse_turn_failure({"error": "x", "code": "login_required"}))
    assert turn_errors.parse_turn_failure({"error": "   "}) is None
    seen = turn_errors.SeenFailures(tmp_path / "seen.json")
    assert seen.is_handled("a") is False and seen.is_reported("a") is False
    seen.mark_reported("a")
    assert seen.is_handled("a") is True and seen.is_reported("a") is True
    assert turn_errors.SeenFailures(tmp_path / "seen.json").is_reported("a") is True
    # Entries of older versions mean the user answered, but not that a report was sent.
    (tmp_path / "old.json").write_text('["b"]', encoding="utf-8")
    old = turn_errors.SeenFailures(tmp_path / "old.json")
    assert old.is_handled("b") is True and old.is_reported("b") is False


def test_subscription_depends_on_the_host_shipping_the_event(monkeypatch: pytest.MonkeyPatch) -> None:
    from importlib import util

    from user_feedback import extension

    assert extension._host_provides_turn_failed() is True
    # A host without the event module must not get a handler for it.
    monkeypatch.setattr(util, "find_spec", lambda name: None)
    assert extension._host_provides_turn_failed() is False


@pytest.mark.asyncio
async def test_a_failed_turn_reported_by_the_request_layer_shows_the_entry(
    host: Host, tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # End to end across both sides: the request layer reports a failed turn
    # on the host's bus, and the installed plugin answers with the entry.
    await install(host, tmp_path)
    await ready(host)
    monkeypatch.setattr(assembly, "get_extension_bus", lambda: host.bus)
    request = AgentRequest(
        request_id="req-1",
        channel_id="web",
        session_id="sess-1",
        req_method=ReqMethod.CHAT_SEND,
        is_stream=True,
        params={"request_id": "q-1"},
        metadata={"ws_id": CONNECTION},
    )
    event = RuntimeEvent(
        request_id="req-1",
        channel_id="web",
        session_id="sess-1",
        payload={"event_type": "chat.error", "error": "Model call failed", "code": "MODEL_TIMEOUT"},
        is_complete=True,
    )

    assert ExecutionRequests.__new__(ExecutionRequests)._report_turn_failure(
        request, event, started=True, streaming=True
    ) is True
    await asyncio.gather(*list(session_turn_failure._PENDING))

    rendered = _rendered_turn_frames(host)
    assert [frame["target"]["instance_key"] for frame in rendered] == ["req-1"]
    assert ENTRY_TEXT in _frame_text(rendered[-1])
    await click_turn(host, "report.issue")
    _key, form = find(host, "Form")
    description = form["props"]["initialValues"]["description"]
    assert "Model call failed" in description and "MODEL_TIMEOUT" in description and "req-1" in description


def _loaded_module(name: str) -> object:
    """Return the installed plugin's copy of one of its modules.

    The loader imports the installed plugin under its own package name, which
    is not the copy a plain ``from user_feedback import ...`` would give.
    """

    loaded = [
        module for module in list(sys.modules.values())
        if getattr(module, "__name__", "").endswith(f".user_feedback.{name}")
    ]
    assert loaded, f"the feedback plugin module {name} is not loaded"
    return loaded[0]


def _hold_submission(monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, threading.Event]:
    """Make the next submission wait until the test releases it.

    Every loaded copy of the submitter module is patched.
    """

    loaded = [_loaded_module("submitter")]
    started, release = threading.Event(), threading.Event()
    real = loaded[0].submit_feedback

    def held(**kwargs: Any) -> Any:
        started.set()
        if not release.wait(10):
            raise AssertionError("the submission was never released")
        return real(**kwargs)

    for module in loaded:
        monkeypatch.setattr(module, "submit_feedback", held)
    return started, release


@pytest.mark.asyncio
async def test_a_report_in_flight_does_not_overwrite_a_dialog_opened_again(
    host: Host, tmp_path: Path, workspace: Path, cloud: Cloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    await install(host, tmp_path)
    await ready(host)
    await fail_turn(host, _failure())
    assert (await click_turn(host, "report.issue")).accepted
    _key, form = find(host, "Form")
    values = dict(form["props"]["initialValues"])
    started, release = _hold_submission(monkeypatch)
    submitting = asyncio.create_task(click(host, "submit", values))
    assert await asyncio.to_thread(started.wait, 10)
    # While the first report is still on its way, the user closes the dialog
    # and opens the form of the same turn again.
    assert (await cancel(host)).accepted
    assert (await click_turn(host, "report.issue")).accepted
    release.set()
    assert (await submitting).accepted
    # The report went out, so the turn reads 「已反馈」; the dialog opened again
    # still shows its freshly filled-in form, not the outcome of the first one.
    assert len(cloud.requests) == 1
    assert REPORTED_TEXT in _frame_text(_rendered_turn_frames(host)[-1])
    assert SUCCESS_TEXT not in text_values(host)
    _key, modal = find(host, "Modal")
    assert modal["props"]["open"] is True
    _key, form = find(host, "Form")
    assert form["props"]["initialValues"]["description"] == values["description"]


@pytest.mark.asyncio
async def test_a_report_in_flight_does_not_block_the_next_dialog(
    host: Host, tmp_path: Path, workspace: Path, cloud: Cloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    await install(host, tmp_path)
    await open_bug_form(host)
    _key, form = find(host, "Form")
    values = dict(form["props"]["initialValues"], description="提交任务后页面一直显示加载中")
    started, release = _hold_submission(monkeypatch)
    submitting = asyncio.create_task(click(host, "submit", values))
    assert await asyncio.to_thread(started.wait, 10)
    assert (await cancel(host)).accepted
    # The dialog opens again and answers clicks while the first report is still on its way.
    assert (await click(host, "open")).accepted
    assert "请选择要反馈的内容" in text_values(host)
    release.set()
    assert (await submitting).accepted
    # The late result of the closed dialog does not replace the new one.
    assert len(cloud.requests) == 1
    assert SUCCESS_TEXT not in text_values(host)
    assert "请选择要反馈的内容" in text_values(host)
