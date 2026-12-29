# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Replay jiuwendive with the optional Open Skydive runtime and isolated desktop I/O."""

from __future__ import annotations

import asyncio
import base64
import ctypes
import json
import os
import sqlite3
import sys
import threading
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from typing import BinaryIO
from unittest.mock import Mock

import httpx
import pytest

HAS_OPENSKYDIVE = find_spec("openskydive") is not None
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not HAS_OPENSKYDIVE, reason="Requires the optional Open Skydive runtime"),
]

if HAS_OPENSKYDIVE:
    from openskydive.act import backend as input_backends
    from openskydive.act import windows as win32
    from openskydive.act.events import OSEvent
    from openskydive.act.interrupt import ESC_KEYCODE
    from openskydive.capture import backends, displays
    from openskydive.commands import Command, parse_line
    from openskydive.decide.base import Answer, Question
    from openskydive.decide.local import LocalDecider
    from openskydive.safety import KillSwitch
    from openskydive.tasks import TaskStore
    from openskydive.types import DisplayGeometry, Frame
    from PIL import Image

    from jiuwenswarm.channels.desktop.electron import jiuwendive_worker as worker


class Replay:
    """Supply synthetic screen frames and SSE chunks. Record actual executor events."""

    name = "replay"

    def __init__(self) -> None:
        self.replies: list[str] = []
        self.prompts: list[str] = []
        self.systems: list[str] = []
        self.images: list[str] = []
        self.events: list[tuple[str, str]] = []
        self.posted: list[OSEvent] = []
        self.threads: set[threading.Thread] = set()
        self.stores: list[TaskStore] = []
        self.freeze = False
        self.animate = False
        self.cursor_stuck = False
        self.position = (10.0, 20.0)
        self.waiting = asyncio.Event()
        self.revision = 0
        self.focus = worker.InputFocus("AXTextField", True, False, element=object(), pid=42, window=object())

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        self.threads.add(threading.current_thread())
        if self.animate:
            self.revision += 1
        shade = 32 + (self.revision * 47) % 192
        frame = Image.new("RGB", (160, 100), (shade, shade, 120))
        frame.paste("white", (10, 20, 100, 40))
        return frame

    def _refresh(self) -> None:
        if not self.freeze:
            self.revision += 1

    def post(self, event: OSEvent) -> None:
        self.posted.append(event)
        self.events.append((event.kind, event.text or event.key or event.button))
        if event.kind in {"mouse_move", "mouse_drag"} and not self.cursor_stuck:
            self.position = (event.x, event.y)
        asyncio.get_running_loop().call_soon(self._refresh)

    async def activate(self, name: str, kill: KillSwitch) -> bool:
        self.events.append(("open", name))
        asyncio.get_running_loop().call_soon(self._refresh)
        return not kill.stopped

    async def respond(self, request: httpx.Request) -> httpx.Response:
        data = json.loads(request.content)
        parts = data["messages"][-1]["content"]
        self.systems.append(data["messages"][0]["content"])
        self.images.append(parts[0]["image_url"]["url"])
        self.prompts.append(parts[-1]["text"])
        if not self.replies:
            return httpx.Response(503, text="No more scripted replies")
        reply = self.replies.pop(0)
        if reply == "<wait>":
            self.waiting.set()
            await asyncio.Event().wait()
        chunks = (reply[:3], reply[3:])
        records = [json.dumps({"choices": [{"delta": {"content": chunk}}]}) for chunk in chunks]
        return httpx.Response(200, text="".join(f"data: {line}\n\n" for line in records) + "data: [DONE]\n\n")


@pytest.fixture
async def replay(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Replay]:
    """Exercise the real planner, frame ring, safety gate, executor and task store."""
    desktop = Replay()
    for key in tuple(os.environ):
        if key.startswith(("OPENSKYDIVE_", "JIUWENDIVE_")) or key == "OPENAI_COMPATIBLE_API_KEY":
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("OPENSKYDIVE_PROVIDER", "ollama:replay")
    monkeypatch.setenv("OPENSKYDIVE_FPS", "60")
    monkeypatch.setenv("OPENSKYDIVE_APP_RESPONSE_TIMEOUT_S", "0.2")
    monkeypatch.setenv("OPENSKYDIVE_MAX_TURNS", "6")
    monkeypatch.setattr(worker, "sys", SimpleNamespace(platform="darwin", stdin=sys.stdin))
    # The parser, planner and injector consult their own platform imports.
    # Keep the runner's actual sys.platform and asyncio event loop unchanged.
    for module in ("platforms", "act.keys", "act.executor", "act.backend", "capture.backends"):
        monkeypatch.setattr(f"openskydive.{module}.sys", worker.sys)
    monkeypatch.setattr(worker, "permissions", lambda: True)
    monkeypatch.setattr(worker.UserInputMonitor, "start", Mock())
    monkeypatch.setattr(worker.UserInputMonitor, "stop", Mock())
    monkeypatch.setattr(worker, "pick_display", lambda index: DisplayGeometry(1, 0, 0, 160, 100))
    monkeypatch.setattr(worker, "list_displays", lambda: [worker.pick_display(0)])
    monkeypatch.setattr(worker, "make_backend", lambda prefer, excluded: desktop)
    monkeypatch.setattr(worker, "make_input_backend", lambda live: desktop)
    monkeypatch.setattr(worker, "cursor_position", lambda: desktop.position)
    monkeypatch.setattr(worker, "desktop_hints", lambda: [])
    monkeypatch.setattr(worker, "focused_input", lambda: desktop.focus)
    monkeypatch.setattr(worker, "front_window", lambda: worker.InputFocus(pid=42, window=123))
    monkeypatch.setitem(sys.modules, "CoreFoundation", SimpleNamespace(CFEqual=lambda left, right: left is right))
    monkeypatch.setattr(worker, "activate_app", desktop.activate)
    monkeypatch.setattr("openskydive.act.ax.element_chain", lambda x, y: [])

    def store() -> TaskStore:
        instance = TaskStore()
        desktop.stores.append(instance)
        return instance

    monkeypatch.setattr("openskydive.brain.loop.TaskStore", store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(desktop.respond)) as client:
        monkeypatch.setattr("openskydive.providers._http.client", lambda base_url: client)
        yield desktop
    assert all(not thread.is_alive() for thread in desktop.threads)
    for instance in desktop.stores:
        with pytest.raises(sqlite3.ProgrammingError):
            instance.db.execute("SELECT 1")


def _write(pipe: BinaryIO, command: str | dict[str, str] | None) -> None:
    pipe.write((json.dumps(command, ensure_ascii=False) + "\n").encode())


@asynccontextmanager
async def _conversation(expected: str = "ready") -> AsyncIterator[tuple[BinaryIO, asyncio.Queue[str]]]:
    """Use the same newline-delimited stdin stream and responses as Electron."""
    read_fd, write_fd = os.pipe()
    statuses: asyncio.Queue[str] = asyncio.Queue()
    async with asyncio.timeout(5):
        with os.fdopen(read_fd, "rb") as reader, os.fdopen(write_fd, "wb", buffering=0) as writer:
            worker.sys.stdin = reader
            serving = asyncio.create_task(worker.serve(statuses.put_nowait))
            try:
                assert await statuses.get() == expected
                yield writer, statuses
            finally:
                writer.close()
                await serving
        worker.UserInputMonitor.start.assert_called_once()
        worker.UserInputMonitor.stop.assert_called_once()


async def test_chinese_search_then_switch_to_editor_in_one_session(replay: Replay) -> None:
    replay.replies = [
        'open "Safari"\n',
        'press cmd+l\n',
        'type "春季花期"\n',
        'press return\n',
        'done "搜索结果可见"\n',
        'open "TextEdit"\n',
        'type "春季花期"\n',
        'done "编辑器中可见关键词"\n',
    ]
    async with _conversation() as (writer, statuses):
        _write(writer, "在 Safari 搜索春季花期")
        assert await statuses.get() == "done"
        _write(writer, "把刚才的关键词写入文本编辑器")
        assert await statuses.get() == "done"
        _write(writer, "停一下")
        assert await statuses.get() == "voiceStop"
    assert replay.events == [
        ("open", "Safari"),
        ("key_down", "cmd"), ("key_down", "l"), ("key_up", "l"), ("key_up", "cmd"),
        ("unicode", "春季花期"), ("key_down", "return"), ("key_up", "return"),
        ("open", "TextEdit"), ("unicode", "春季花期"),
    ]
    assert len(replay.prompts) == 8
    assert all(image.startswith("data:image/jpeg;base64,") for image in replay.images)
    assert len(set(replay.images[:5])) == 5
    assert len(set(replay.images[5:])) == 3
    assert "春季花期" in replay.prompts[5] and "刚才的关键词" in replay.prompts[5]
    assert len(replay.stores) == 2


async def test_copy_from_editor_to_notes_drag_and_correct_in_one_session(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    editor = replace(replay.focus, role="AXTextArea")
    notes = replace(editor, element=object(), pid=43, window=object())
    monkeypatch.setattr(worker, "focused_input", lambda: notes if ("open", "Notes") in replay.events else editor)
    replay.replies = [
        'open "TextEdit"\n', 'type "周五计划"\n', "double 20 30\n", "press cmd+c\n", 'done "已复制"\n',
        'open "Notes"\n', "press cmd+n\n", "press cmd+v\n", "scroll 110 70 0 120\n",
        "drag 50 60 110 70\n", 'done "已移动"\n',
        "press cmd+a\n", "<wait>",
        'type "周日计划"\n', 'done "已改为周日计划"\n',
    ]
    async with _conversation() as (writer, statuses):
        _write(writer, "在文本编辑中输入周五计划，双击选中并复制")
        assert await statuses.get() == "done"
        _write(writer, "粘贴到备忘录新笔记，向下滚动，把这项拖到右侧")
        assert await statuses.get() == "done"
        _write(writer, "全选后改成周六计划")
        await replay.waiting.wait()
        _write(writer, None)
        assert await statuses.get() == "superseded"
        _write(writer, "改成周日计划，保留当前选区")
        assert await statuses.get() == "done"
        _write(writer, "停止")
        assert await statuses.get() == "voiceStop"

    assert len(replay.stores) == 4 and len(replay.prompts) == 15
    assert "周五计划" in replay.prompts[5]
    assert "周六计划" in replay.prompts[13] and "周日计划" in replay.prompts[13]
    assert [item for item in replay.events if item[0] in {"open", "unicode"}] == [
        ("open", "TextEdit"), ("unicode", "周五计划"), ("open", "Notes"), ("unicode", "周日计划"),
    ]
    assert [event.key for event in replay.posted if event.kind == "key_down"] == [
        "cmd", "c", "cmd", "n", "cmd", "v", "cmd", "a",
    ]
    assert [event.key for event in replay.posted if event.kind == "key_up"] == [
        "c", "cmd", "n", "cmd", "v", "cmd", "a", "cmd",
    ]
    clicks = [event for event in replay.posted if event.kind in {"mouse_down", "mouse_up"}]
    assert [event.click_state for event in clicks[:4]] == [1, 1, 2, 2]
    assert all((event.x, event.y) == (20.5, 30.5) for event in clicks[:4])
    assert [(event.dx, event.dy) for event in replay.posted if event.kind == "scroll"] == [(0, -3)]
    assert [(event.kind, event.x, event.y) for event in clicks[4:]] == [
        ("mouse_down", 50.5, 60.5), ("mouse_up", 110.5, 70.5),
    ]
    drag = [event for event in replay.posted if event.kind == "mouse_drag"]
    assert len(drag) == 8 and (drag[-1].x, drag[-1].y) == (110.5, 70.5)


async def test_manual_takeover_mid_drag_releases_mouse_before_other_actions(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = worker.DesktopSession(worker.settings())
    monkeypatch.setattr(worker, "DesktopSession", lambda cfg: session)
    post = replay.post

    def take_over(event: OSEvent) -> None:
        post(event)
        if event.kind == "mouse_drag":
            session.monitor.handle("mouse_move", None, tagged=False)

    monkeypatch.setattr(replay, "post", take_over)
    replay.replies = ["drag 50 60 110 70\n", 'type "不得执行"\n']
    async with _conversation() as (writer, statuses):
        _write(writer, "把这项拖到右侧，然后输入内容")
        assert await statuses.get() == "interrupted"
    assert [event.kind for event in replay.posted] == ["mouse_move", "mouse_down", "mouse_drag", "mouse_up"]
    assert len(replay.prompts) == 1


@pytest.mark.parametrize(("change", "expected"), [
    ("field", "uncertain"), ("window", "uncertain"), ("password", "blocked"),
])
async def test_mac_default_input_rechecks_the_target_between_unicode_chunks(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    expected: str,
) -> None:
    switched = {
        "field": replace(replay.focus, element=object()),
        "window": replace(replay.focus, window=object()),
        "password": replace(replay.focus, secure=True),
    }[change]
    monkeypatch.setattr(worker, "focused_input", lambda: switched if replay.posted else replay.focus)
    first_chunk = "甲" * 20
    replay.replies = [f'type "{first_chunk}不得继续"\n', "press return\n", 'done "完成"\n']
    result = await worker.DesktopSession(worker.settings()).run("输入一段文字并回车")
    assert replay.events == [("unicode", first_chunk)]
    assert result == expected
    assert len(replay.images) == 1


async def test_mac_target_change_mid_paste_only_releases_command(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = replace(replay.focus, element=object())
    monkeypatch.setattr(worker, "focused_input", lambda: other if replay.posted else replay.focus)
    replay.replies = ["press cmd+v\n", 'done "已粘贴"\n']
    result = await worker.DesktopSession(worker.settings()).run("粘贴到这里")
    assert replay.events == [("key_down", "cmd"), ("key_up", "cmd")]
    assert result == "uncertain"


async def test_mac_address_bar_focus_change_allows_key_releases_and_later_text(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = replace(replay.focus, role="AXWebArea", editable=False, element=object())
    monkeypatch.setattr(worker, "focused_input", lambda: replay.focus if ("key_down", "l") in replay.events else page)
    replay.replies = ["press cmd+l\n", 'type "春季花期"\n', 'done "地址栏中可见春季花期"\n']
    assert await worker.DesktopSession(worker.settings()).run("在地址栏输入春季花期") == "done"
    assert replay.events == [
        ("key_down", "cmd"), ("key_down", "l"), ("key_up", "l"), ("key_up", "cmd"),
        ("unicode", "春季花期"),
    ]


async def test_mac_window_change_mid_drag_still_releases_the_mouse(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = replace(replay.focus, window=object())
    monkeypatch.setattr(worker, "focused_input", lambda: other if ("mouse_drag", "left") in replay.events else replay.focus)
    replay.replies = ["drag 50 60 110 70\n", 'done "已移动"\n']
    result = await worker.DesktopSession(worker.settings()).run("拖到右侧")
    assert [event.kind for event in replay.posted] == ["mouse_move", "mouse_down", "mouse_drag", "mouse_up"]
    assert result == "uncertain"


@pytest.mark.parametrize("platform", ["darwin", "win32"])
@pytest.mark.parametrize("stalled", [True, False])
async def test_default_capture_loss_cancels_inference_before_stale_input(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    stalled: bool,
) -> None:
    """Lose unfiltered capture while an inference is pending or just about to return."""
    worker.sys.platform = platform
    loop = asyncio.get_running_loop()
    lost = asyncio.Event()
    grab = replay.grab

    def lose_after_request(display: DisplayGeometry, max_edge: int) -> Image.Image:
        if replay.prompts:
            loop.call_soon_threadsafe(lost.set)
            raise backends.CaptureError("screen unavailable")
        return grab(display, max_edge)

    async def delayed_response(request: httpx.Request) -> httpx.Response:
        response = await replay.respond(request)
        await lost.wait()
        return response

    monkeypatch.setattr(replay, "grab", lose_after_request)
    replay.replies = ["<wait>" if stalled else 'type "过时的输入"\n']
    session = worker.DesktopSession(worker.settings())
    async with httpx.AsyncClient(transport=httpx.MockTransport(delayed_response)) as client:
        monkeypatch.setattr("openskydive.providers._http.client", lambda base_url: client)
        async with asyncio.timeout(2):
            result = await session.run("输入示例")
    assert lost.is_set() and len(replay.images) == 1
    assert not replay.events and session.executor is None
    assert result == "blocked"


@pytest.fixture(params=["darwin", "win32"])
def dual_display(replay: Replay, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Replay:
    """Use real upstream cursor-based display selection over simulated display geometries."""
    worker.sys.platform = request.param
    if request.param == "win32":
        replay.focus = worker.InputFocus("Edit", True, False, element=(42, 1), pid=42, window=101)
    scale = 1 if request.param == "win32" else 2
    screens = [
        DisplayGeometry(1, 0, 0, 160, 100, scale=scale),
        DisplayGeometry(2, -160, -20, 160, 100, scale=scale, is_main=False),
    ]
    monkeypatch.setattr(displays, "list_displays", lambda: screens)
    monkeypatch.setattr(displays, "cursor_position", worker.cursor_position)
    monkeypatch.setattr(worker, "list_displays", displays.list_displays)
    monkeypatch.setattr(worker, "pick_display", displays.pick_display)
    return replay


@pytest.mark.parametrize(("bounds", "action"), [
    ((-155, 0, -60, 30), 'type "测试"'),
    ((-10, 10, 60, 20), "press enter"),
    ((10, 90, 60, 110), "press ctrl+v"),
    ((20, 0, 20, 30), "hold shift"),
    (None, "press a"),
])
async def test_dual_display_keyboard_requires_visible_focus(
    dual_display: Replay,
    monkeypatch: pytest.MonkeyPatch,
    bounds: tuple[int, int, int, int] | None,
    action: str,
) -> None:
    monkeypatch.setattr(worker, "focus_bounds", lambda focus: bounds)
    dual_display.replies = [action + "\n", 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("操作当前窗口") == "blocked"
    assert not dual_display.events


async def test_dual_display_negative_origin_allows_click_then_text_in_visible_field(
    dual_display: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dual_display.position = (-26, 60)

    def bounds(focus: worker.InputFocus) -> tuple[int, int, int, int]:
        if ("mouse_up", "left") in dual_display.events:
            return -160, -20, 0, 80
        return 10, 10, 50, 30

    monkeypatch.setattr(worker, "focus_bounds", bounds)
    dual_display.replies = ["click 20 30\n", 'type "可见目标"\n', 'done "已输入"\n']
    assert await worker.DesktopSession(worker.settings()).run("点击左侧屏幕的输入框并输入可见目标") == "done"
    first = dual_display.posted[0]
    assert (first.kind, first.x, first.y) == ("mouse_move", -139.5, 10.5)
    assert dual_display.events[-1] == ("unicode", "可见目标")


async def test_dual_display_field_moved_between_unicode_chunks_stops_input(
    dual_display: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def bounds(focus: worker.InputFocus) -> tuple[int, int, int, int]:
        return (-120, 10, -10, 20) if dual_display.events else (10, 10, 120, 20)

    monkeypatch.setattr(worker, "focus_bounds", bounds)
    first_chunk = "甲" * 20
    dual_display.replies = [f'type "{first_chunk}不得继续"\n', 'done "完成"\n']
    result = await worker.DesktopSession(worker.settings()).run("输入一段文字")
    assert dual_display.events == [("unicode", first_chunk)]
    assert result == "blocked"


async def test_dual_display_reconfiguration_mid_shortcut_allows_only_modifier_release(
    dual_display: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = worker.list_displays()
    resized = [replace(original[0], width_pt=120)]
    monkeypatch.setattr(worker, "list_displays", lambda: resized if dual_display.events else original)
    monkeypatch.setattr(worker, "focus_bounds", lambda focus: (10, 10, 80, 30))
    dual_display.replies = ["press ctrl+v\n", 'done "已粘贴"\n']
    assert await worker.DesktopSession(worker.settings()).run("粘贴到这里") == "blocked"
    assert dual_display.events == [("key_down", "control"), ("key_up", "control")]


def test_single_display_skips_geometry_queries_until_display_identity_is_lost(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bounds = Mock(return_value=(10, 10, 80, 30))
    monkeypatch.setattr(worker, "focus_bounds", bounds)
    selected = worker.pick_display(0)
    assert worker.focus_on_display(replay.focus, selected)
    monkeypatch.setattr(worker, "list_displays", Mock(side_effect=OSError("display unavailable")))
    assert not worker.focus_on_display(replay.focus, selected)
    bounds.assert_not_called()


def test_mac_focus_bounds_use_only_position_and_size(replay: Replay, monkeypatch: pytest.MonkeyPatch) -> None:
    location = SimpleNamespace(x=-120.0, y=10.0)
    size = SimpleNamespace(width=105.0, height=30.0)
    ax = Mock(kAXValueCGPointType=1, kAXValueCGSizeType=2)
    ax.AXUIElementCopyAttributeValue.side_effect = lambda node, key, out: (0, key)
    shapes = {("AXPosition", 1): location, ("AXSize", 2): size}
    ax.AXValueGetValue.side_effect = lambda value, kind, out: (True, shapes[value, kind])
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    assert worker.focus_bounds(replay.focus) == (-120, 10, -15, 40)
    assert {call.args[1] for call in ax.AXUIElementCopyAttributeValue.call_args_list} == {"AXPosition", "AXSize"}
    ax.AXUIElementCopyAttributeValue.side_effect = lambda node, key, out: (-25205, None)
    assert worker.focus_bounds(replay.focus) is None


@pytest.fixture
def restricted(replay: Replay, monkeypatch: pytest.MonkeyPatch) -> Replay:
    """Keep all excluded-app tests off the real window server, even on fallback."""
    monkeypatch.setenv("OPENSKYDIVE_EXCLUDE_BUNDLE_IDS", "org.example.private")
    monkeypatch.setattr(worker, "bundle_for_pid", lambda pid: "org.example.Private" if pid == 43 else "org.example.Notes")
    monkeypatch.setattr(backends, "MSSBackend", Mock(return_value=replay))
    monkeypatch.setattr(backends, "sys", SimpleNamespace(platform="darwin"))
    replay.name = "screencapturekit"
    return replay


async def test_sck_failure_does_not_fall_back_or_poison_the_next_session(
    restricted: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "ScreenCaptureKit", None)
    monkeypatch.setattr(worker, "make_backend", backends.make_backend)
    assert await worker.DesktopSession(worker.settings()).run("打开文档") == "blocked"
    backends.MSSBackend.assert_not_called()
    assert not restricted.prompts and not restricted.threads and not restricted.events

    monkeypatch.delenv("OPENSKYDIVE_EXCLUDE_BUNDLE_IDS")
    restricted.name = "mss"
    restricted.replies = ['type "公开内容"\n', 'done "已输入"\n']
    assert await worker.DesktopSession(worker.settings()).run("输入公开内容") == "done"
    backends.MSSBackend.assert_called_once()
    assert restricted.events == [("unicode", "公开内容")]


@pytest.mark.parametrize("first", [True, False])
async def test_sck_failure_aborts_before_using_a_stale_frame(
    restricted: Replay,
    monkeypatch: pytest.MonkeyPatch,
    first: bool,
) -> None:
    grab = restricted.grab

    def lose_capture(display: DisplayGeometry, max_edge: int) -> Image.Image:
        restricted.threads.add(threading.current_thread())
        if first or restricted.waiting.is_set():
            raise backends.CaptureError("capture unavailable")
        return grab(display, max_edge)

    monkeypatch.setattr(restricted, "grab", lose_capture)
    restricted.replies = ["<wait>"]
    session = worker.DesktopSession(worker.settings())
    async with asyncio.timeout(2):
        assert await session.run("输入示例") == "blocked"
    assert len(restricted.prompts) == (0 if first else 1)
    assert not restricted.events and session.executor is None
    backends.MSSBackend.assert_not_called()


async def test_exclusions_reject_an_unfiltered_capture_backend(
    restricted: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    restricted.name = "mss"
    factory = Mock(return_value=restricted)
    monkeypatch.setattr(worker, "make_backend", factory)
    assert await worker.DesktopSession(worker.settings()).run("显示当前内容") == "blocked"
    factory.assert_called_once_with("sck", ["org.example.private"])
    assert not restricted.threads and not restricted.prompts and not restricted.events


@pytest.mark.parametrize("missing_filter", [False, True])
async def test_sck_rebuilds_filter_when_an_excluded_app_appears(
    restricted: Replay,
    monkeypatch: pytest.MonkeyPatch,
    missing_filter: bool,
) -> None:
    """Use the pinned SCK backend with simulated OS content and capture callbacks."""
    filters: list[tuple[str, ...]] = []
    private_app = SimpleNamespace(bundleIdentifier=lambda: "org.example.Private")
    content = SimpleNamespace(
        displays=lambda: [SimpleNamespace(displayID=lambda: 1)],
        applications=lambda: [private_app] if filters else [],
    )
    framework = Mock()
    initializer = framework.SCContentFilter.alloc.return_value.initWithDisplay_excludingApplications_exceptingWindows_
    if missing_filter:
        initializer.return_value = None
    else:
        initializer.side_effect = lambda display, apps, windows: tuple(app.bundleIdentifier() for app in apps)

    def capture(
        selected: tuple[str, ...],
        configuration: object,
        reply: Callable[[object, object | None], None],
    ) -> None:
        filters.append(selected)
        reply(object(), None)

    framework.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_.side_effect = capture
    monkeypatch.setitem(sys.modules, "ScreenCaptureKit", framework)
    monkeypatch.setattr(backends.SCKBackend, "_content", lambda backend: content)
    monkeypatch.setattr(backends, "_cgimage_to_pil", lambda image: restricted.grab(worker.pick_display(0), 160))
    monkeypatch.setattr(worker, "make_backend", backends.make_backend)
    restricted.replies = ['type "公开内容"\n', 'done "已输入"\n']
    result = await worker.DesktopSession(worker.settings()).run("输入公开内容")
    backends.MSSBackend.assert_not_called()
    if missing_filter:
        assert result == "blocked" and not filters and not restricted.prompts and not restricted.events
    else:
        assert result == "done"
        assert len(filters) > 1 and filters[0] == ()
        assert all(selected == ("org.example.Private",) for selected in filters[1:])


@pytest.mark.parametrize("bundle", ["org.example.Private", None])
async def test_excluded_or_unknown_foreground_is_blocked_before_capture(
    restricted: Replay,
    monkeypatch: pytest.MonkeyPatch,
    bundle: str | None,
) -> None:
    monkeypatch.setattr(worker, "bundle_for_pid", lambda pid: bundle)
    statuses = []
    await worker.serve(statuses.append)
    assert statuses == ["permissions"]
    worker.UserInputMonitor.start.assert_not_called()
    assert await worker.DesktopSession(worker.settings()).run("输入示例") == "blocked"
    assert not restricted.threads and not restricted.prompts and not restricted.events


@pytest.mark.parametrize("switch_before_input", [True, False])
async def test_excluded_foreground_stops_the_current_plan(
    restricted: Replay,
    monkeypatch: pytest.MonkeyPatch,
    switch_before_input: bool,
) -> None:
    protected = replace(restricted.focus, pid=43)

    def focus() -> worker.InputFocus:
        switched = restricted.prompts if switch_before_input else restricted.events
        return protected if switched else restricted.focus

    monkeypatch.setattr(worker, "focused_input", focus)
    restricted.replies = ['type "公开内容"\n', "press return\n", 'done "已完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("在当前页面输入公开内容") == "blocked"
    assert restricted.events == ([] if switch_before_input else [("unicode", "公开内容")])
    assert len(restricted.prompts) == 1


@pytest.mark.parametrize("secure", [False, True])
async def test_protected_foreground_stops_visual_step_verification(
    restricted: Replay,
    monkeypatch: pytest.MonkeyPatch,
    secure: bool,
) -> None:
    cfg = worker.settings()
    cfg.decider = "structured:ollama:judge"
    if secure:
        cfg.exclude_bundle_ids = []
    protected = replace(restricted.focus, secure=True) if secure else replace(restricted.focus, pid=43)
    monkeypatch.setattr(worker, "focused_input", lambda: protected if restricted.events else restricted.focus)
    restricted.replies = [
        'type "公开内容"\n',
        '{"answers":[{"name":"risk","score":0}]}',
        '{"answers":[{"name":"step_done","probability":1}]}',
    ]
    assert await worker.DesktopSession(cfg).run("输入公开内容") == "blocked"
    assert restricted.events == [("unicode", "公开内容")]
    assert len(restricted.prompts) == 2
    assert json.loads(restricted.prompts[1])["questions"][0]["name"] == "risk"


async def test_excluded_foreground_mid_drag_only_allows_mouse_release(
    restricted: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    protected = replace(restricted.focus, pid=43)

    def focus() -> worker.InputFocus:
        return protected if ("mouse_drag", "left") in restricted.events else restricted.focus

    monkeypatch.setattr(worker, "focused_input", focus)
    restricted.replies = ["drag 50 60 110 70\n", 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("拖至右侧") == "blocked"
    assert [event.kind for event in restricted.posted] == ["mouse_move", "mouse_down", "mouse_drag", "mouse_up"]
    assert len(restricted.prompts) == 1


async def test_excluded_foreground_mid_typing_stops_the_rest_of_the_burst(
    restricted: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    protected = replace(restricted.focus, pid=43)
    monkeypatch.setattr(worker, "focused_input", lambda: protected if restricted.events else restricted.focus)
    first_chunk = "甲" * 20
    restricted.replies = [f'type "{first_chunk}不得继续"\n', 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("输入一段文字") == "blocked"
    assert restricted.events == [("unicode", first_chunk)]
    assert len(restricted.prompts) == 1


async def test_screen_inspection_avoids_accessibility_text_queries(
    restricted: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_text = Mock(return_value=[])
    monkeypatch.setattr("openskydive.act.ax.element_chain", read_text)
    restricted.replies = ["inspect 10 10 30 40\n", 'say "Which item?"\n']
    result = await worker.DesktopSession(worker.settings()).run("Inspect this item")
    assert json.loads(result) == {"question": "Which item?"}
    read_text.assert_not_called()
    assert not restricted.events


@pytest.mark.parametrize("running", [True, False])
async def test_excluded_application_cannot_be_launched_or_activated(
    monkeypatch: pytest.MonkeyPatch,
    running: bool,
) -> None:
    app = Mock()
    app.localizedName.return_value = "Private"
    app.bundleURL.return_value.path.return_value = "/Applications/Private.app"
    app.bundleIdentifier.return_value = "org.example.Private"
    workspace = Mock()
    workspace.runningApplications.return_value = [app] if running else []
    workspace.fullPathForApplication_.return_value = "/Applications/Private.app"
    app_kit, foundation = Mock(), Mock()
    app_kit.NSWorkspace.sharedWorkspace.return_value = workspace
    foundation.NSBundle.bundleWithPath_.return_value = app
    monkeypatch.setitem(sys.modules, "AppKit", app_kit)
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    kill = KillSwitch()
    assert not await worker.activate_app("Private", kill, worker.ExcludedApps(["org.example.private"]))
    assert kill.stopped
    app.activateWithOptions_.assert_not_called()
    workspace.launchApplication_.assert_not_called()


@pytest.mark.parametrize("secure", [False, True])
async def test_duplicate_return_cannot_send_a_newly_protected_screen_to_the_judge(
    restricted: Replay,
    monkeypatch: pytest.MonkeyPatch,
    secure: bool,
) -> None:
    restricted.animate = True
    restricted.replies = ["press return\n", "press enter\n", '{"answers":[{"name":"step_done","probability":1}]}']
    session = worker.DesktopSession(worker.settings())
    protected = replace(restricted.focus, secure=True) if secure else replace(restricted.focus, pid=43)

    def focus() -> worker.InputFocus:
        if session.executor and session.executor.duplicate_submit:
            return protected
        return restricted.focus

    monkeypatch.setattr(worker, "focused_input", focus)
    assert await session.run("搜索关键词") == "blocked"
    assert len(restricted.prompts) == 2
    assert restricted.events == [("key_down", "return"), ("key_up", "return")]


async def test_safari_page_does_not_accept_text_until_address_bar_has_focus(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def focus() -> worker.InputFocus:
        if ("key_up", "l") in replay.events:
            return replay.focus
        return replace(replay.focus, role="AXWebArea", editable=False)

    monkeypatch.setattr(worker, "focused_input", focus)
    replay.replies = [
        'open "Safari"\n',
        'type "上海天气"\npress return\ndone "已搜索"\n',
        'press cmd+l\n',
        'type "上海天气"\n',
        'press return\n',
        'done "天气搜索结果可见"\n',
    ]
    async with _conversation() as (writer, statuses):
        _write(writer, "打开 Safari 搜索上海天气")
        assert await statuses.get() == "done"
    assert len(replay.prompts) == 6
    assert replay.events == [
        ("open", "Safari"),
        ("key_down", "cmd"), ("key_down", "l"), ("key_up", "l"), ("key_up", "cmd"),
        ("unicode", "上海天气"), ("key_down", "return"), ("key_up", "return"),
    ]


async def test_mac_secure_field_blocks_text_and_following_keys(replay: Replay) -> None:
    replay.focus = replace(replay.focus, secure=True)
    replay.replies = ['type "示例内容"\npress return\n', 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("输入示例内容") == "blocked"
    assert not replay.events


async def test_mac_text_area_supports_chinese_text(replay: Replay) -> None:
    replay.focus = replace(replay.focus, role="AXTextArea")
    replay.replies = ['type "春季花期"\n', 'done "已输入"\n']
    assert await worker.DesktopSession(worker.settings()).run("在编辑器里输入春季花期") == "done"
    assert replay.events == [("unicode", "春季花期")]


@pytest.mark.parametrize(
    ("change", "action"),
    [
        ("pid", "click 20 30"),
        ("pid", "press cmd+l"),
        ("window", "click 20 30"),
        ("window", "press cmd+l"),
        ("window", "press return"),
        ("element", "press enter"),
        ("element", 'type "示例内容"'),
        ("element", "press cmd+v"),
    ],
)
async def test_target_change_during_planning_cannot_redirect_input(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    action: str,
) -> None:
    other = {
        "pid": replace(replay.focus, pid=43),
        "window": replace(replay.focus, window=object()),
        "element": replace(replay.focus, element=object()),
    }[change]
    monkeypatch.setattr(worker, "focused_input", lambda: other if replay.prompts else replay.focus)
    replay.replies = [action + "\n", 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("在这里操作") == "uncertain"
    assert not replay.events


@pytest.mark.parametrize("missing", ["pid", "window", "element"])
async def test_missing_identity_does_not_authorize_input(replay: Replay, missing: str) -> None:
    replay.focus = {
        "pid": replace(replay.focus, pid=0),
        "window": replace(replay.focus, window=None),
        "element": replace(replay.focus, element=None),
    }[missing]
    replay.replies = ['type "示例内容"\n', 'done "已输入"\n']
    assert await worker.DesktopSession(worker.settings()).run("输入示例内容") == "uncertain"
    assert not replay.events


async def test_same_text_can_be_used_in_different_apps_in_one_utterance(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    editor = worker.InputFocus("AXTextArea", True, False, element=object(), pid=43, window=object())
    monkeypatch.setattr(worker, "focused_input", lambda: editor if ("open", "TextEdit") in replay.events else replay.focus)
    replay.replies = [
        'type "春季花期"\n', 'open "TextEdit"\n', 'type "春季花期"\n', 'done "两个窗口都已输入"\n',
    ]
    result = await worker.DesktopSession(worker.settings()).run("在这里和文本编辑器中各输入一次春季花期")
    assert result == "done"
    assert replay.events == [("unicode", "春季花期"), ("open", "TextEdit"), ("unicode", "春季花期")]


@pytest.mark.parametrize("top_pid", [42, 99])
def test_missing_ax_app_requires_the_frontmost_visible_window_to_match(
    monkeypatch: pytest.MonkeyPatch,
    top_pid: int,
) -> None:
    monkeypatch.setattr(worker, "sys", SimpleNamespace(platform="darwin"))
    workspace = Mock()
    workspace.frontmostApplication.return_value.processIdentifier.return_value = 42
    app_kit = Mock()
    app_kit.NSWorkspace.sharedWorkspace.return_value = workspace
    windows = [
        {"pid": 99, "layer": 10, "id": 110},
        {"pid": top_pid, "layer": 0, "id": 123},
        {"pid": 42, "layer": 0, "id": 456},
    ]
    quartz = SimpleNamespace(
        kCGWindowLayer="layer", kCGWindowOwnerPID="pid", kCGWindowNumber="id",
        kCGWindowListOptionOnScreenOnly=1, kCGWindowListExcludeDesktopElements=16, kCGNullWindowID=0,
        CGWindowListCopyWindowInfo=Mock(return_value=windows),
    )
    services = Mock()
    services.AXUIElementCopyAttributeValue.return_value = (-25205, None)
    monkeypatch.setitem(sys.modules, "ApplicationServices", services)
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    monkeypatch.setitem(sys.modules, "AppKit", app_kit)
    monkeypatch.setitem(sys.modules, "Foundation", Mock())
    focus = worker.focused_input()
    quartz.CGWindowListCopyWindowInfo.assert_called_once_with(17, 0)
    assert focus == (worker.InputFocus(pid=42, window=123) if top_pid == 42 else worker.InputFocus())


@pytest.mark.parametrize("action", ["click 20 30", "press cmd+l", "press return", 'type "测试"'])
async def test_window_number_alone_does_not_authorize_input(replay: Replay, action: str) -> None:
    replay.focus = worker.InputFocus(pid=42, window=123)
    replay.replies = [action + "\n", 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("在这里操作") == "uncertain"
    assert not replay.events


@pytest.mark.parametrize("still_frontmost", [True, False])
async def test_open_rechecks_window_if_accessibility_becomes_available_during_planning(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
    still_frontmost: bool,
) -> None:
    first = worker.InputFocus(pid=42, window=123)
    monkeypatch.setattr(worker, "focused_input", lambda: replay.focus if replay.prompts else first)
    if not still_frontmost:
        monkeypatch.setattr(worker, "front_window", lambda: replace(first, window=456))
    replay.replies = ['open "TextEdit"\n', 'done "编辑器可见"\n']
    result = await worker.DesktopSession(worker.settings()).run("打开文本编辑器")
    assert result == ("done" if still_frontmost else "uncertain")
    assert replay.events == ([("open", "TextEdit")] if still_frontmost else [])


@pytest.mark.parametrize(
    ("attributes", "writable", "allowed", "secure"),
    [
        ({"AXRole": "AXWebArea"}, set(), False, False),
        ({"AXRole": "AXTextField", "AXSubrole": "AXSearchField"}, {"AXValue"}, True, False),
        ({"AXRole": "AXTextArea", "AXEditable": True}, set(), True, False),
        ({"AXRole": "AXTextArea", "AXReadOnly": True}, {"AXSelectedText"}, False, False),
        ({"AXRole": "AXTextField", "AXEnabled": False}, {"AXValue"}, False, False),
        ({"AXRole": "AXTextField", "AXSubrole": "AXSecureTextField"}, {"AXValue"}, False, True),
        ({"AXRole": "AXTextField", "AXProtectedContent": True}, {"AXValue"}, False, True),
    ],
)
def test_mac_focus_uses_control_metadata_without_reading_contents(
    monkeypatch: pytest.MonkeyPatch,
    attributes: dict[str, str | bool],
    writable: set[str],
    allowed: bool,
    secure: bool,
) -> None:
    system, application, window, field = object(), object(), object(), object()
    queried: set[str] = set()

    def read(element: object, name: str, output: None) -> tuple[int, object]:
        queried.add(name)
        if element is system and name == "AXFocusedApplication":
            return 0, application
        if element is application and name == "AXFocusedWindow":
            return 0, window
        if element is system and name == "AXFocusedUIElement":
            return 0, field
        if element is field and name in attributes:
            return 0, attributes[name]
        return -25205, None

    services = SimpleNamespace(
        AXUIElementCreateSystemWide=lambda: system,
        AXUIElementGetPid=lambda element, output: (0, 42) if element is application else (-1, 0),
        AXUIElementCopyAttributeValue=read,
        AXUIElementIsAttributeSettable=lambda element, name, output: (0, name in writable),
    )
    monkeypatch.setitem(sys.modules, "ApplicationServices", services)
    monkeypatch.setattr(worker, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(worker, "front_window", lambda: worker.InputFocus())
    focus = worker.focused_input()
    assert focus.pid == 42 and focus.window is window and focus.element is field
    assert focus.role == attributes["AXRole"]
    assert focus.secure is secure
    assert (focus.editable and not focus.secure) is allowed
    assert queried.isdisjoint({"AXValue", "AXSelectedText", "AXTitle", "AXDescription"})


@pytest.mark.parametrize("speech", [
    "停", "停止！", "请停止", "别点了", "打开应用\n停一下", "打开应用，停一下。",
    "请停止。打开浏览器", "先停一下，搜索天气", "打开浏览器；停一下；搜索天气",
    "Stop, open Safari", "Open Notes. Please stop! Type hello", "Search for weather; stop.",
])
async def test_stop_phrase_preempts_unexecuted_speech(replay: Replay, speech: str) -> None:
    async with _conversation() as (writer, statuses):
        _write(writer, speech)
        assert await statuses.get() == "voiceStop"
    assert not replay.prompts and not replay.events


@pytest.mark.parametrize("speech", [
    "停止录制，保存文件", "打开应用，停止播放音乐。", "Stop recording, save the file.", "Search for bus stops.",
])
def test_stop_inside_a_task_does_not_cancel_the_session(speech: str) -> None:
    assert not worker.stop_requested(speech)


def test_streaming_asr_bounds_quiet_lead_in_and_keeps_soft_onset_and_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    np = pytest.importorskip("numpy")
    recognizer = Mock()
    recognizer.create_stream.side_effect = Mock
    recognizer.is_ready.return_value = False
    recognizer.get_result.return_value = "识别结果"
    model = SimpleNamespace(from_paraformer=Mock(return_value=recognizer))
    monkeypatch.setitem(sys.modules, "sherpa_onnx", SimpleNamespace(OnlineRecognizer=model))
    transcriber = worker.LocalTranscriber(Path("unused"))

    def feed(samples: list[int], final: bool = False) -> str:
        data = np.asarray(samples, dtype="<i2").tobytes()
        return transcriber.decode(base64.b64encode(data).decode("ascii"), final)

    first = transcriber.stream
    assert feed([8, -8] * 8000 + [12, -10]) == ""
    first.accept_waveform.assert_not_called()
    assert feed([16, -16, -32768, 500]) == "识别结果"
    rate, wave = first.accept_waveform.call_args.args
    assert rate == 16000 and len(wave) == 2560 + 2
    assert not np.any(wave[:-322])
    np.testing.assert_array_equal(wave[-6:] * 32768, [12, -10, 16, -16, -32768, 500])
    assert feed([0, 8, -8, 0], final=True) == "识别结果"
    np.testing.assert_array_equal(first.accept_waveform.call_args_list[1].args[1] * 32768, [0, 8, -8, 0])
    first.input_finished.assert_called_once()

    following = transcriber.stream
    assert following is not first
    assert feed([8, -8] * 1000, final=True) == ""
    following.accept_waveform.assert_not_called()
    assert feed([24, 500]) == "识别结果"
    _, wave = following.accept_waveform.call_args.args
    assert len(wave) == 2562 and not np.any(wave[:2560])


@pytest.mark.parametrize("streaming", [False, True])
async def test_low_confidence_speech_can_only_stop(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
    streaming: bool,
) -> None:
    recognizer = Mock()
    if streaming:
        monkeypatch.setenv("JIUWENDIVE_ASR_DIR", "unused")
        monkeypatch.setattr(worker, "LocalTranscriber", lambda directory: recognizer)
    async with _conversation("streaming" if streaming else "ready") as (writer, statuses):
        _write(writer, {"stopOnly": "打开文本编辑器"})
        assert await statuses.get() == "superseded"
        _write(writer, {"stopOnly": "停一下"})
        assert await statuses.get() == "voiceStop"
    recognizer.decode.assert_not_called()
    assert not replay.prompts and not replay.events


async def test_clarification_supplies_context_without_acting(replay: Replay) -> None:
    replay.replies = ['say "在哪个应用中停止录制？"\n', 'click 20 30\n', 'done "录制已停止"\n']
    async with _conversation() as (writer, statuses):
        _write(writer, "停止录制")
        assert json.loads(await statuses.get()) == {"question": "在哪个应用中停止录制？"}
        assert not replay.events
        _write(writer, "现在的这个窗口")
        assert await statuses.get() == "done"
    assert "停止录制" in replay.prompts[1] and "现在的这个窗口" in replay.prompts[1]
    assert replay.events == [("mouse_move", "left"), ("mouse_down", "left"), ("mouse_up", "left")]


async def test_interrupt_then_correct_without_finishing_old_action(replay: Replay) -> None:
    replay.replies = ['hold shift\ntype "过期文本"\n', "<wait>", 'type "纠正后的文本"\n', 'done "输入成功"\n']
    async with _conversation() as (writer, statuses):
        _write(writer, "输入原来的内容")
        await replay.waiting.wait()
        _write(writer, None)
        assert await statuses.get() == "superseded"
        assert replay.events == [("key_down", "shift"), ("key_up", "shift")]
        _write(writer, "改为输入纠正后的文本")
        assert await statuses.get() == "done"
    assert replay.events[2:] == [("unicode", "纠正后的文本")]
    assert "原来的内容" in replay.prompts[-1]


async def test_resuming_interrupted_task_does_not_retype_posted_text(replay: Replay) -> None:
    replay.replies = ['type "已输入"\n', "<wait>", 'type "已输入"\n', 'done "完成"\n']
    async with _conversation() as (writer, statuses):
        _write(writer, "输入已输入")
        await replay.waiting.wait()
        _write(writer, None)
        assert await statuses.get() == "superseded"
        _write(writer, "继续刚才的操作")
        assert await statuses.get() == "uncertain"
    assert replay.events == [("unicode", "已输入")]


async def test_eof_cancels_inference_and_releases_held_keys(replay: Replay) -> None:
    replay.replies = ['hold shift\n', "<wait>"]
    async with _conversation() as (writer, statuses):
        _write(writer, "按住 Shift 键")
        await replay.waiting.wait()
        writer.close()
        assert await statuses.get() == "interrupted"
    assert replay.events == [("key_down", "shift"), ("key_up", "shift")]


async def test_concurrent_final_is_rejected_without_replaying_either_request(replay: Replay) -> None:
    replay.replies = ["<wait>", 'type "不得执行"\n']
    async with _conversation() as (writer, statuses):
        _write(writer, "先查询")
        await replay.waiting.wait()
        _write(writer, "并发请求")
        assert await statuses.get() == "rejected"
    assert len(replay.prompts) == 1 and not replay.events


async def test_model_deadline_cancels_stalled_stream(replay: Replay) -> None:
    cfg = worker.settings()
    cfg.max_seconds = 0.3
    replay.replies = ["<wait>"]
    session = worker.DesktopSession(cfg)
    async with asyncio.timeout(2):
        assert await session.run("搜索春季花期") == "uncertain"
    assert replay.waiting.is_set() and not replay.events
    assert session.executor is None


async def test_double_escape_ends_session_and_ignores_late_speech(replay: Replay) -> None:
    session = worker.DesktopSession(worker.settings())
    session.monitor.handle("key_down", ESC_KEYCODE, True, now=1.0)
    session.monitor.handle("key_down", ESC_KEYCODE, False, now=1.2)
    assert not session.kill.stopped
    session.monitor.handle("key_down", ESC_KEYCODE, False, now=1.4)
    assert await session.run("打开应用") == "interrupted"
    assert not replay.events and not replay.prompts


async def test_user_takeover_during_planning_stops_and_forgets_history(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replay.replies = ['type "测试"\n', 'done "输入完成"\n', "<wait>"]
    session = worker.DesktopSession(worker.settings())
    monkeypatch.setattr(worker, "DesktopSession", lambda cfg: session)
    async with _conversation() as (writer, statuses):
        _write(writer, "输入测试")
        assert await statuses.get() == "done"
        assert session.history
        _write(writer, "接着搜索")
        await replay.waiting.wait()
        session.monitor.handle("mouse_down", None, tagged=False)
        assert await statuses.get() == "interrupted"
    assert not session.history
    assert replay.events == [("unicode", "测试")]


@pytest.mark.parametrize("confidence", [0.5, None])
async def test_neutral_or_timed_out_verifier_stops_before_next_input(
    replay: Replay,
    confidence: float | None,
) -> None:
    verified: list[str] = []

    class Verifier(LocalDecider):
        name = "visual-verifier"

        async def decide(
            self,
            questions: list[Question],
            *,
            text: str = "",
            images: Sequence[Frame] = (),
            state: dict | None = None,
        ) -> list[Answer]:
            if questions[0].name == "step_done":
                verified.append(images[0].data_url())
                if confidence is None:
                    raise TimeoutError
                return [Answer("step_done", "predicate", probability=confidence)]
            return await super().decide(questions, text=text, images=images, state=state)

    replay.replies = ['click 20 30\n', 'type "未确认焦点"\n', 'done "已输入"\n']
    session = worker.DesktopSession(worker.settings())
    session.decider = Verifier()
    assert await session.run("点选输入框并输入") == "uncertain"
    assert verified and verified[0] != replay.images[0]
    assert [kind for kind, _ in replay.events] == ["mouse_move", "mouse_down", "mouse_up"]


@pytest.mark.parametrize("decider", ["local", "heuristic", "none"])
async def test_unchanged_screen_does_not_authorize_followup_typing_or_done(replay: Replay, decider: str) -> None:
    cfg = worker.settings()
    cfg.decider = decider
    replay.freeze = True
    replay.replies = ['open "TextEdit"\ntype "错误位置"\ndone "输入成功"\n', 'done "输入成功"\n']
    result = await worker.DesktopSession(cfg).run("打开文本编辑器并输入")
    assert replay.events == [("open", "TextEdit")]
    assert result != "done"


async def test_repeated_model_turn_cannot_type_again(replay: Replay) -> None:
    replay.replies = ['type "只输入一次"\n', 'type "只输入一次"\ndone "输入成功"\n']
    assert await worker.DesktopSession(worker.settings()).run("输入一次") == "uncertain"
    assert replay.events == [("unicode", "只输入一次")]


async def test_followup_search_can_replan_after_duplicate_typing(replay: Replay) -> None:
    replay.replies = [
        'type "上海天气"\n', 'press return\n', 'done "上海天气已显示"\n',
        'press cmd+l\n', 'type "杭州天气"\n',
        'type "杭州天气"\npress return\ndone "忽略旧计划"\n',
        'press return\n', 'done "杭州天气已显示"\n',
    ]
    session = worker.DesktopSession(worker.settings())
    assert await session.run("搜索上海天气") == "done"
    assert await session.run("把刚才的城市改成杭州，再搜一下") == "done"
    assert replay.events == [
        ("unicode", "上海天气"), ("key_down", "return"), ("key_up", "return"),
        ("key_down", "cmd"), ("key_down", "l"), ("key_up", "l"), ("key_up", "cmd"),
        ("unicode", "杭州天气"), ("key_down", "return"), ("key_up", "return"),
    ]
    assert len(replay.prompts) == 8
    assert "重复输入已拦截" in replay.prompts[6]
    assert "忽略旧计划" not in replay.prompts[6]


async def test_duplicate_typing_never_automatically_submits_or_loops(replay: Replay) -> None:
    replay.replies = ['type "report"\n', 'type "report"\npress return\n', 'type "report"\n', 'press return\n']
    assert await worker.DesktopSession(worker.settings()).run("Type report") == "uncertain"
    assert replay.events == [("unicode", "report")]
    assert len(replay.prompts) == 3
    assert "Duplicate typing was blocked" in replay.prompts[2]


async def test_reobserving_input_requires_the_original_field(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    changed = replace(replay.focus, element=object())
    monkeypatch.setattr(worker, "focused_input", lambda: changed if len(replay.prompts) >= 2 else replay.focus)
    replay.replies = ['type "示例"\n', 'type "示例"\n', 'press return\n']
    assert await worker.DesktopSession(worker.settings()).run("输入示例") == "uncertain"
    assert replay.events == [("unicode", "示例")]
    assert len(replay.prompts) == 2


@pytest.mark.parametrize("spelling", ["return", "enter", "Return"])
def test_upstream_normalizes_submit_key_to_one_return(spelling: str) -> None:
    command = parse_line(f"press {spelling}", width=160, height=100)
    assert isinstance(command, Command)
    assert command.args["keys"] == ["return"]


async def test_no_new_frame_after_duplicate_typing_stops_the_turn(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = worker.FrameRing.wait_for
    session = worker.DesktopSession(worker.settings())
    reobserved = False

    async def wait_for(ring, predicate, timeout, poll=0.015):
        nonlocal reobserved
        if session.executor and session.executor.recheck_typing:
            reobserved = True
            return None
        return await original(ring, predicate, timeout, poll)

    monkeypatch.setattr(worker.FrameRing, "wait_for", wait_for)
    replay.replies = ['type "测试"\n', 'type "测试"\npress return\n', 'press return\n']
    assert await session.run("输入测试") == "uncertain"
    assert reobserved
    assert replay.events == [("unicode", "测试")]
    assert len(replay.prompts) == 2


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [
        ('{"answers":[{"name":"step_done","probability":0.9}]}', "done"),
        ('{"answers":[{"name":"step_done","probability":0.89}]}', "uncertain"),
        ('{"answers":[]}', "uncertain"),
        ('press return\ndone "忽略这条指令"\n', "uncertain"),
        (None, "uncertain"),
    ],
    ids=["confirmed", "weak-evidence", "missing-evidence", "unexpected-action", "provider-error"],
)
async def test_duplicate_return_uses_one_read_only_visual_judgment(
    replay: Replay,
    verdict: str | None,
    expected: str,
) -> None:
    replay.animate = True
    replay.replies = ["press return\n", "press enter\n"]
    if verdict is not None:
        replay.replies.append(verdict)
    result = await worker.DesktopSession(worker.settings()).run("查询上海天气")
    assert replay.events == [("key_down", "return"), ("key_up", "return")]
    assert len(replay.prompts) == 3
    judgment = json.loads(replay.prompts[-1])
    assert [item["name"] for item in judgment["questions"]] == ["step_done"]
    assert "查询上海天气" in judgment["text"]
    assert replay.images[-1] != replay.images[-2]
    assert result == expected


async def test_user_interrupt_cancels_pending_submission_check(replay: Replay) -> None:
    replay.animate = True
    replay.replies = ["press enter\n", "press return\n", "<wait>"]
    async with _conversation() as (writer, statuses):
        _write(writer, "查询上海天气")
        await replay.waiting.wait()
        _write(writer, None)
        assert await statuses.get() == "superseded"
        _write(writer, "停一下")
        assert await statuses.get() == "voiceStop"
    assert replay.events == [("key_down", "return"), ("key_up", "return")]


async def test_capture_loss_cancels_pending_read_only_submission_check(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    grab = replay.grab

    def lose_during_judgment(display: DisplayGeometry, max_edge: int) -> Image.Image:
        if replay.waiting.is_set():
            raise backends.CaptureError("screen unavailable")
        return grab(display, max_edge)

    monkeypatch.setattr(replay, "grab", lose_during_judgment)
    replay.animate = True
    replay.replies = ["press enter\n", "press return\n", "<wait>"]
    session = worker.DesktopSession(worker.settings())
    async with asyncio.timeout(2):
        assert await session.run("查询上海天气") == "blocked"
    assert replay.waiting.is_set() and len(replay.images) == 3
    assert replay.events == [("key_down", "return"), ("key_up", "return")]
    assert session.executor is None and not session.history


@pytest.mark.parametrize("held", [False, True])
async def test_modified_return_is_never_verified_as_plain_return(replay: Replay, held: bool) -> None:
    actions = ["hold cmd", "press return", "press enter"] if held else ["press cmd+return", "press cmd+enter"]
    replay.replies = [action + "\n" for action in actions]
    replay.replies.append('{"answers":[{"name":"step_done","probability":1}]}')
    result = await worker.DesktopSession(worker.settings()).run("执行一次组合键")
    assert replay.events == [("key_down", "cmd"), ("key_down", "return"), ("key_up", "return"), ("key_up", "cmd")]
    assert result == "uncertain" and len(replay.prompts) == len(actions)


@pytest.mark.parametrize("cursor_stuck", [False, True])
async def test_pointer_move_needs_a_new_screen_and_matching_coordinates(replay: Replay, cursor_stuck: bool) -> None:
    replay.cursor_stuck = cursor_stuck
    replay.replies = ['move 10 10\ndone "已完成"\n', 'done "指针已在目标位置"\n']
    result = await worker.DesktopSession(worker.settings()).run("移动鼠标后检查位置")
    assert replay.events == [("mouse_move", "left")]
    if cursor_stuck:
        assert result == "uncertain"
    else:
        assert result == "done"
        assert len(replay.prompts) == 2 and replay.images[0] != replay.images[1]


@pytest.mark.parametrize("script", ['done "完成"\n', 'release all\ndone "完成"\n', 'wait 1\ndone "完成"\n'])
async def test_no_input_is_not_success(replay: Replay, script: str) -> None:
    replay.replies = [script]
    result = await worker.DesktopSession(worker.settings()).run("输入文本")
    assert result != "done"
    assert not replay.events


async def test_unsafe_action_cannot_confirm_itself_or_continue(replay: Replay) -> None:
    cfg = worker.settings()
    cfg.confirmations = False
    cfg.risk_check = "off"
    replay.replies = ['press cmd+delete\ntype "不应继续"\ndone "完成"\n']
    assert await worker.DesktopSession(cfg).run("删除文件") == "blocked"
    assert not replay.events


@pytest.mark.parametrize("key", ["a", "return", "backspace"])
async def test_hold_cannot_inject_a_non_modifier_key(replay: Replay, key: str) -> None:
    replay.replies = [f"hold {key}\n", 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("按住按键") == "blocked"
    assert not replay.events


@pytest.mark.parametrize(("modifier", "key"), [("cmd", "delete"), ("cmd", "backspace"), ("rightcmd", "backspace")])
async def test_held_command_key_cannot_bypass_shortcut_gate(replay: Replay, modifier: str, key: str) -> None:
    replay.replies = [f"hold {modifier}\n", f"press {key}\n", 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("使用组合键") == "blocked"
    assert replay.events == [("key_down", modifier), ("key_up", modifier)]


async def test_permitted_mouse_hold_is_released_on_stop(replay: Replay) -> None:
    replay.replies = ["hold mouse\n", "<wait>"]
    async with _conversation() as (writer, statuses):
        _write(writer, "按住鼠标左键")
        await replay.waiting.wait()
        writer.close()
        assert await statuses.get() == "interrupted"
    assert replay.events == [("mouse_down", "left"), ("mouse_up", "left")]


async def test_clarification_does_not_remove_the_original_risk(replay: Replay) -> None:
    replay.replies = ['say "要删除哪一个？"\n', 'click 20 30\n', 'done "已完成"\n']
    async with _conversation() as (writer, statuses):
        _write(writer, "删除文件")
        assert json.loads(await statuses.get()) == {"question": "要删除哪一个？"}
        _write(writer, "第一个")
        assert await statuses.get() == "blocked"
    assert not replay.events


async def test_monitor_start_failure_closes_session(replay: Replay, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_start(monitor: worker.UserInputMonitor) -> None:
        monitor.error = "permission denied"

    monkeypatch.setattr(worker.UserInputMonitor, "start", fail_start)
    statuses = []
    await worker.serve(statuses.append)
    assert statuses == ["permissions"]
    worker.UserInputMonitor.stop.assert_called_once()
    assert not replay.prompts and not replay.events


@pytest.mark.parametrize("kind", ["key_down", "mouse_down", "mouse_drag", "scroll"])
async def test_manual_takeover_while_waiting_for_transcription(
    replay: Replay, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    session = worker.DesktopSession(worker.settings())
    monkeypatch.setattr(worker, "DesktopSession", lambda cfg: session)
    async with _conversation() as (writer, statuses):
        session.monitor.handle("mouse_down", None, tagged=False)
        assert not session.kill.stopped  # initial system microphone prompt
        writer.write(b'{"listening":true}\n')
        while not session.listening:
            await asyncio.sleep(0.001)
        session.monitor.handle("mouse_move", None, tagged=False)
        assert not session.kill.stopped
        session.monitor.handle(kind, None, tagged=False)
        _write(writer, "late transcript")
        assert await statuses.get() == "interrupted"
    assert not replay.prompts and not replay.events


async def test_missing_local_speech_model_stops_before_listening(replay: Replay, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENDIVE_ASR_DIR", "missing")
    monkeypatch.setattr(worker, "LocalTranscriber", Mock(side_effect=FileNotFoundError()))
    statuses = []
    await worker.serve(statuses.append)
    assert statuses == ["speechModel"]
    worker.UserInputMonitor.start.assert_not_called()
    assert not replay.prompts and not replay.events


async def test_denied_permissions_never_start_listening(replay: Replay, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "permissions", lambda: False)
    statuses = []
    await worker.serve(statuses.append)
    assert statuses == ["permissions"]
    worker.UserInputMonitor.start.assert_not_called()
    assert not replay.prompts and not replay.events


async def test_unsupported_upstream_does_not_reach_desktop(replay: Replay, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "__version__", "0.1.4")
    statuses = []
    await worker.serve(statuses.append)
    assert statuses == ["offline"]
    worker.UserInputMonitor.start.assert_not_called()
    assert not replay.prompts and not replay.events


@pytest.mark.parametrize("provider", ["", "fake", "fake:demo"])
async def test_missing_or_scripted_planner_never_uses_workspace_settings(
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    provider: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "openskydive.toml").write_text('provider = "ollama:workspace"', encoding="utf-8")
    monkeypatch.setenv("OPENSKYDIVE_PROVIDER", provider)
    statuses = []
    await worker.serve(statuses.append)
    assert statuses == ["model"]
    worker.UserInputMonitor.start.assert_not_called()
    assert not replay.prompts and not replay.events


async def test_mac_activation_requires_unambiguous_foreground_app(monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = Mock()
    app_kit = Mock(NSApplicationActivateIgnoringOtherApps=1)
    app_kit.NSWorkspace.sharedWorkspace.return_value = workspace
    monkeypatch.setitem(sys.modules, "AppKit", app_kit)
    foundation = Mock()
    run_loop = foundation.NSRunLoop.currentRunLoop.return_value
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    editor = Mock()
    editor.bundleURL.return_value.path.return_value = "/Applications/TextEdit.app"
    editor.localizedName.return_value = "文本编辑"
    workspace.runningApplications.return_value = [editor, editor]
    assert not await worker.activate_app("TextEdit", KillSwitch())
    assert not await worker.activate_app("/Applications/TextEdit.app", KillSwitch())
    editor.activateWithOptions_.assert_not_called()
    workspace.launchApplication_.assert_not_called()
    workspace.runningApplications.return_value = [editor]
    workspace.frontmostApplication.side_effect = [None, editor]
    assert await worker.activate_app("文本编辑", KillSwitch())
    editor.activateWithOptions_.assert_called_once()
    assert run_loop.runUntilDate_.call_count == 2
    kill = KillSwitch()
    run_loop.runUntilDate_.side_effect = lambda date: kill.trigger("interrupted")
    workspace.frontmostApplication.side_effect = [editor]
    assert not await worker.activate_app("TextEdit", kill)


@pytest.fixture
def windows(replay: Replay, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Mock:
    """Run the pinned Windows parser, backend selection and SendInput encoder against a fake OS."""
    worker.sys.platform = "win32"
    replay.focus = worker.InputFocus("Edit", True, False, element=(42, 1), pid=42, window=101)
    monkeypatch.setattr("openskydive.act.interrupt.ESC_KEYCODE", 0x1B)
    monkeypatch.setattr(backends, "MSSBackend", Mock(return_value=replay))
    monkeypatch.setattr(worker, "make_backend", backends.make_backend)
    monkeypatch.setattr(worker, "make_input_backend", input_backends.make_input_backend)
    monkeypatch.setattr(win32, "ensure_dpi_aware", Mock())
    env = {"SystemRoot": str(tmp_path), "APPDATA": str(tmp_path), "ProgramData": str(tmp_path / "ProgramData")}
    monkeypatch.setattr(win32, "os", SimpleNamespace(environ=env, startfile=Mock()))
    monkeypatch.setattr(win32, "subprocess", Mock())
    monkeypatch.setattr(win32, "packaged_apps", Mock(return_value={}))
    user32 = Mock()
    user32.GetSystemMetrics.side_effect = {76: -160, 77: 0, 78: 320, 79: 100}.__getitem__
    user32.MapVirtualKeyW.return_value = 0
    fake_ctypes = SimpleNamespace(
        WinDLL=Mock(return_value=user32),
        POINTER=ctypes.POINTER,
        c_int=ctypes.c_int,
        sizeof=ctypes.sizeof,
        get_last_error=lambda: 5,
    )
    monkeypatch.setattr(win32, "ctypes", fake_ctypes)

    def send_input(count: int, packets: ctypes.Array, size: int) -> int:
        assert len(packets) == count and size == ctypes.sizeof(win32.INPUT)
        asyncio.get_running_loop().call_soon(replay._refresh)
        return count

    user32.SendInput.side_effect = send_input
    return user32


def _windows_keys(user32: Mock) -> list[tuple[int, int, int]]:
    keys = [packet.ki for call in user32.SendInput.call_args_list for packet in call.args[1] if packet.type == 1]
    assert all(key.dwExtraInfo == win32.OUR_TAG for key in keys)
    return [(key.wVk, key.wScan, key.dwFlags) for key in keys]


async def test_windows_search_refocuses_then_submits_unicode_once(
    windows: Mock,
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = replace(replay.focus, role="Document", editable=False, element=(42, 2))
    monkeypatch.setattr(worker, "focused_input", lambda: replay.focus if windows.SendInput.called else page)
    replay.replies = [
        'type "春雨🌧"\npress enter\ndone "已搜索"\n',
        "press ctrl+l\n",
        'type "春雨🌧"\n',
        "press enter\n",
        'done "搜索结果可见"\n',
    ]
    async with _conversation() as (writer, statuses):
        _write(writer, "搜索春雨🌧")
        assert await statuses.get() == "done"
        _write(writer, "停一下")
        assert await statuses.get() == "voiceStop"
    assert len(replay.images) == 5
    assert "Windows" in replay.systems[0]
    assert "ctrl+l" in (replay.systems[0] + replay.prompts[0]).lower()
    assert "cmd+l" not in replay.prompts[0].lower()
    assert _windows_keys(windows) == [
        (0xA2, 0, 0), (0x4C, 0, 0), (0x4C, 0, 2), (0xA2, 0, 2),
        (0, ord("春"), 4), (0, ord("春"), 6), (0, ord("雨"), 4), (0, ord("雨"), 6),
        (0, 0xD83C, 4), (0, 0xD83C, 6), (0, 0xDF27, 4), (0, 0xDF27, 6),
        (0x0D, 0, 0), (0x0D, 0, 2),
    ]


async def test_windows_rechecks_duplicate_input_without_replaying_keys(windows: Mock, replay: Replay) -> None:
    replay.replies = ['type "星"\n', 'type "星"\npress return\n', 'done "文本已显示"\n']
    assert await worker.DesktopSession(worker.settings()).run("在记事本输入星") == "done"
    assert len(replay.prompts) == 3
    assert _windows_keys(windows) == [(0, ord("星"), 4), (0, ord("星"), 6)]


async def test_windows_pointer_dispatch_uses_virtual_desktop_coordinates(windows: Mock, replay: Replay) -> None:
    replay.replies = ["double 20 30\n", "scroll 110 70 0 120\n", "drag 50 60 110 70\n", 'done "已移动"\n']
    assert await worker.DesktopSession(worker.settings()).run("双击选中，滚动后拖到右边") == "done"
    mouse = [packet.mi for call in windows.SendInput.call_args_list for packet in call.args[1]]
    assert all(event.dwExtraInfo == win32.OUR_TAG for event in mouse)
    assert [event.dwFlags for event in mouse if event.dwFlags != 0xC001] == [2, 4, 2, 4, 0x800, 2, 4]
    moves = [(event.dx, event.dy) for event in mouse if event.dwFlags == 0xC001]
    # Pixel centres, with another 160-pixel display to the left of this display.
    assert moves[0] == (round(180.5 * 65535 / 319), round(30.5 * 65535 / 99))
    assert moves[-1] == (round(270.5 * 65535 / 319), round(70.5 * 65535 / 99))


async def test_windows_static_copy_rechecks_a_later_frame(windows: Mock, replay: Replay) -> None:
    replay.freeze = True
    replay.replies = ["press ctrl+c\n", 'done "已复制选中项"\n']
    cfg = worker.settings()
    cfg.heartbeat_s = 0.05
    assert await worker.DesktopSession(cfg).run("复制选中的文本") == "done"
    assert len(replay.images) == 2 and replay.images[0] == replay.images[1]
    assert _windows_keys(windows) == [(0xA2, 0, 0), (0x43, 0, 0), (0x43, 0, 2), (0xA2, 0, 2)]


@pytest.mark.parametrize(
    ("change", "action"),
    [
        ({"pid": 44}, "click 30 50"),
        ({"window": 102}, "press ctrl+l"),
        ({"element": (42, 2)}, "press enter"),
        ({"element": (42, 2)}, "press ctrl+v"),
        ({"element": (42, 2)}, 'type "示例"'),
    ],
)
async def test_windows_target_change_after_planning_cannot_redirect_input(
    windows: Mock,
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, object],
    action: str,
) -> None:
    other = replace(replay.focus, **change)
    monkeypatch.setattr(worker, "focused_input", lambda: other if replay.prompts else replay.focus)
    replay.replies = [action + "\n", 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("在此处操作") == "uncertain"
    windows.SendInput.assert_not_called()


@pytest.mark.parametrize("during_planning", [False, True])
async def test_windows_secure_control_prevents_image_and_input(
    windows: Mock,
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
    during_planning: bool,
) -> None:
    secure = replace(replay.focus, secure=True)
    monkeypatch.setattr(worker, "focused_input", lambda: replay.focus if during_planning and not replay.prompts else secure)
    replay.replies = ['type "示例"\npress enter\n', 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("输入示例") == "blocked"
    assert len(replay.images) == int(during_planning)
    windows.SendInput.assert_not_called()


async def test_windows_exclusions_never_allow_unfiltered_mss(
    windows: Mock,
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENSKYDIVE_EXCLUDE_BUNDLE_IDS", "org.example.private")
    statuses = []
    await worker.serve(statuses.append)
    assert statuses == ["permissions"]
    worker.UserInputMonitor.start.assert_not_called()
    assert await worker.DesktopSession(worker.settings()).run("操作屏幕") == "blocked"
    backends.MSSBackend.assert_not_called()
    windows.SendInput.assert_not_called()
    assert not replay.threads and not replay.images


@pytest.mark.parametrize("command", [
    "press shift+delete", "hold a", "press cmd+l", "press rightwin+r", "hold win", "press ctrl+fn", "hold fn",
])
async def test_windows_risky_shortcut_is_stopped_before_sendinput(
    windows: Mock,
    replay: Replay,
    command: str,
) -> None:
    replay.replies = [command + "\n", 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("使用快捷键") == "blocked"
    windows.SendInput.assert_not_called()


@pytest.mark.parametrize(("modifier", "key", "vk"), [("shift", "del", 0xA0), ("rightshift", "delete", 0xA1)])
async def test_windows_held_modifier_cannot_bypass_delete_gate(
    windows: Mock,
    replay: Replay,
    modifier: str,
    key: str,
    vk: int,
) -> None:
    replay.replies = [f"hold {modifier}\n", f"press {key}\n", 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("使用组合键") == "blocked"
    assert _windows_keys(windows) == [(vk, 0, 0), (vk, 0, 2)]


@pytest.mark.parametrize("sent", [0, 1])
async def test_windows_sendinput_rejection_cannot_submit_or_claim_success(
    windows: Mock,
    replay: Replay,
    sent: int,
) -> None:
    windows.SendInput.side_effect = None
    windows.SendInput.return_value = sent
    replay.replies = ['type "测试"\n', "press enter\n", 'done "已完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("输入测试并回车") == "blocked"
    windows.SendInput.assert_called_once()
    assert len(replay.prompts) == 1


async def test_windows_focus_switch_between_unicode_chunks_cuts_off_the_rest(
    windows: Mock,
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = replace(replay.focus, element=(42, 9))
    monkeypatch.setattr(worker, "focused_input", lambda: other if windows.SendInput.called else replay.focus)
    first_chunk = "甲" * 20
    replay.replies = [f'type "{first_chunk}不得继续"\n', 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("输入一段文字") == "uncertain"
    assert _windows_keys(windows) == [(0, ord("甲"), 4), (0, ord("甲"), 6)] * 20
    assert len(replay.images) == 1


async def test_windows_manual_takeover_releases_held_input_and_ignores_late_speech(
    windows: Mock,
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = worker.DesktopSession(worker.settings())
    monkeypatch.setattr(worker, "DesktopSession", lambda cfg: session)
    replay.replies = ["hold ctrl\n", "<wait>", 'type "不得执行"\n']
    async with _conversation() as (writer, statuses):
        _write(writer, "按住控制键")
        await replay.waiting.wait()
        session.monitor.handle("key_down", 0xA2, tagged=True)
        assert not session.kill.stopped
        session.monitor.handle("key_down", 0x1B, tagged=False)
        assert await statuses.get() == "interrupted"
    assert await session.run("继续") == "interrupted"
    assert len(replay.images) == 2
    assert _windows_keys(windows) == [(0xA2, 0, 0), (0xA2, 0, 2)]


@pytest.fixture
def windows_uia(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Model foreground metadata without loading a native UIA provider."""
    monkeypatch.setattr(worker, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setitem(sys.modules, "win32gui", Mock(GetForegroundWindow=Mock(return_value=101)))
    monkeypatch.setitem(sys.modules, "win32process", Mock(GetWindowThreadProcessId=Mock(return_value=(3, 42))))
    control = Mock(
        CurrentProcessId=42,
        CurrentHasKeyboardFocus=True,
        CurrentIsPassword=False,
        CurrentControlType=50004,
        CurrentIsEnabled=True,
    )
    control.GetRuntimeId.return_value = [42, 7]
    control.GetCurrentPropertyValue.side_effect = {30043: True, 30046: False}.__getitem__
    automation = Mock()
    automation.GetFocusedElement.return_value = control
    monkeypatch.setattr(worker, "windows_automation", lambda: automation)
    return control


@pytest.mark.parametrize(("control_type", "role"), [(50003, "ComboBox"), (50004, "Edit"), (50030, "Document")])
def test_windows_focus_reads_only_control_identity_and_editability(
    windows_uia: Mock,
    control_type: int,
    role: str,
) -> None:
    windows_uia.CurrentControlType = control_type
    focus = worker.focused_input()
    assert focus == worker.InputFocus(role, True, False, (42, 7), 42, 101)
    assert focus.matches(worker.focused_input())
    assert [call.args[0] for call in windows_uia.GetCurrentPropertyValue.call_args_list] == [30043, 30046] * 2
    windows_uia.GetCurrentPropertyValue.side_effect = {30043: True, 30046: True}.__getitem__
    assert not worker.focused_input().editable


def test_windows_permissions_require_accessible_non_password_focus(windows_uia: Mock) -> None:
    assert worker.permissions()
    windows_uia.CurrentIsPassword = True
    assert not worker.permissions()
    windows_uia.CurrentIsPassword = False
    windows_uia.GetRuntimeId.side_effect = OSError("UI Automation unavailable")
    assert not worker.permissions()


@pytest.mark.parametrize("change", ["runtime_id", "password", "keyboard_focus", "pid"])
def test_windows_focus_bounds_revalidate_the_control(windows_uia: Mock, change: str) -> None:
    windows_uia.CurrentBoundingRectangle = SimpleNamespace(left=-120, top=10, right=-15, bottom=40)
    focus = worker.focused_input()
    assert worker.focus_bounds(focus) == (-120, 10, -15, 40)
    if change == "runtime_id":
        windows_uia.GetRuntimeId.return_value = [42, 8]
    elif change == "password":
        windows_uia.CurrentIsPassword = True
    elif change == "keyboard_focus":
        windows_uia.CurrentHasKeyboardFocus = False
    else:
        windows_uia.CurrentProcessId = 99
    assert worker.focus_bounds(focus) is None


@pytest.mark.parametrize("reason", ["password", "other_process", "lost_focus", "changed_window", "missing_control"])
def test_windows_untrusted_focus_fails_closed(windows_uia: Mock, reason: str) -> None:
    if reason == "password":
        windows_uia.CurrentIsPassword = True
    elif reason == "other_process":
        windows_uia.CurrentProcessId = 99
    elif reason == "lost_focus":
        windows_uia.CurrentHasKeyboardFocus = False
    elif reason == "changed_window":
        sys.modules["win32gui"].GetForegroundWindow.side_effect = [101, 102]
    else:
        windows_uia.GetRuntimeId.side_effect = OSError("unavailable")
    focus = worker.focused_input()
    assert focus.secure and not focus.editable
    if reason == "password":
        windows_uia.GetCurrentPropertyValue.assert_not_called()


@pytest.mark.parametrize("read_only", [False, True, None])
def test_windows_text_pattern_requires_explicit_writable_selection(
    windows_uia: Mock,
    monkeypatch: pytest.MonkeyPatch,
    read_only: bool | None,
) -> None:
    library = SimpleNamespace(IUIAutomationTextPattern=object())
    monkeypatch.setitem(sys.modules, "comtypes.gen.UIAutomationClient", library)
    windows_uia.CurrentControlType = 50030
    windows_uia.GetCurrentPropertyValue.side_effect = {30043: False, 30040: True}.__getitem__
    pattern = windows_uia.GetCurrentPattern.return_value.QueryInterface.return_value
    selection = pattern.GetSelection.return_value
    selection.Length = 1
    target = selection.GetElement.return_value
    target.GetAttributeValue.return_value = read_only
    focus = worker.focused_input()
    assert not focus.secure and focus.editable is (read_only is False)
    windows_uia.GetCurrentPattern.assert_called_once_with(10014)
    target.GetAttributeValue.assert_called_once_with(40015)
    target.GetText.assert_not_called()


async def test_windows_cross_app_input_then_interrupt_and_correct_in_one_session(
    windows: Mock,
    replay: Replay,
    tmp_path: Path,
) -> None:
    """Exercise the upstream system app launcher and worker's Start Menu resolver."""
    editor = tmp_path / "System32" / "notepad.exe"
    notes = tmp_path / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "示例笔记.lnk"
    for entry in (editor, notes):
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.touch()

    def open_editor(args: list[str], *, shell: bool, close_fds: bool) -> None:
        replay.focus = replace(replay.focus, pid=43, window=102, element=(43, 1))

    def open_notes(path: str) -> None:
        replay.focus = replace(replay.focus, pid=44, window=103, element=(44, 1))

    win32.subprocess.Popen.side_effect = open_editor
    win32.os.startfile.side_effect = open_notes
    replay.animate = True
    replay.replies = [
        'open "Notepad"\ntype "不能沿用旧画面"\n', 'type "周五"\n',
        'open "示例笔记"\n', 'type "周五"\n', 'done "两个应用均可见周五"\n',
        "press ctrl+a\n", "<wait>",
        'type "周日"\n', 'done "已改为周日"\n',
    ]
    async with _conversation() as (writer, statuses):
        _write(writer, "在记事本和示例笔记中分别输入周五")
        assert await statuses.get() == "done"
        _write(writer, "全选后改成周六")
        await replay.waiting.wait()
        _write(writer, None)
        assert await statuses.get() == "superseded"
        _write(writer, "改成周日，沿用当前选区")
        assert await statuses.get() == "done"
        _write(writer, "停止")
        assert await statuses.get() == "voiceStop"
    win32.subprocess.Popen.assert_called_once_with([str(editor)], shell=False, close_fds=True)
    win32.os.startfile.assert_called_once_with(str(notes))
    assert "周六" in replay.prompts[-2] and "改成周日" in replay.prompts[-2]
    keys = _windows_keys(windows)
    assert "".join(chr(scan) for _, scan, flags in keys if flags == 4) == "周五周五周日"
    assert [(vk, flags) for vk, _, flags in keys if vk] == [(0xA2, 0), (0x41, 0), (0x41, 2), (0xA2, 2)]
    assert len(replay.stores) == 3


async def test_windows_open_without_foreground_change_cannot_type_into_old_app(
    windows: Mock,
    replay: Replay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Advance the worker's foreground polling deadline without affecting asyncio.
    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=iter(range(0, 90, 3)).__next__))
    win32.packaged_apps.return_value = {"示例笔记": "Notes_123!Notes"}
    replay.animate = True
    replay.replies = ['open "示例笔记"\n', 'type "不应落在旧窗口"\n', 'done "完成"\n']
    assert await worker.DesktopSession(worker.settings()).run("打开示例笔记并输入内容") == "uncertain"
    win32.os.startfile.assert_called_once_with("shell:AppsFolder\\Notes_123!Notes")
    windows.SendInput.assert_not_called()
    assert len(replay.prompts) == 1


async def test_windows_stop_while_resolving_store_app_cancels_launch(windows: Mock, replay: Replay) -> None:
    session = worker.DesktopSession(worker.settings())

    def installed_apps() -> dict[str, str]:
        session.stop()
        return {"示例笔记": "Notes_123!Notes"}

    win32.packaged_apps.side_effect = installed_apps
    replay.replies = ['open "示例笔记"\n', 'type "不得输入"\n']
    assert await session.run("打开示例笔记") == "interrupted"
    win32.packaged_apps.assert_called_once()
    win32.os.startfile.assert_not_called()
    win32.subprocess.Popen.assert_not_called()
    windows.SendInput.assert_not_called()


@pytest.mark.parametrize("label", ["示例笔记", "../示例笔记", "C:\\Apps\\Editor.exe"])
def test_windows_launcher_rejects_ambiguous_labels_and_paths(
    windows: Mock,
    tmp_path: Path,
    label: str,
) -> None:
    for parent in (tmp_path, tmp_path / "ProgramData"):
        menu = parent / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        menu.mkdir(parents=True)
        (menu / "示例笔记.lnk").touch()
    with pytest.raises(ValueError):
        worker.windows_launcher(label)
    win32.packaged_apps.assert_not_called()
    win32.os.startfile.assert_not_called()
    win32.subprocess.Popen.assert_not_called()
    windows.SendInput.assert_not_called()
