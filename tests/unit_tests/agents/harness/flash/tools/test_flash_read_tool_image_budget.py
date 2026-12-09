# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""read_file 图片请求体预算：单图上限、单次调用图片数上限。

回归焦点（OfficeAce 2026-12-01 ``413 Request Entity Too Large``）：``read_file`` 一次读
入 9 张 1600x900 PNG（合计 14.3MB），单图未超 agent-core 的 3.6MB 上限被原样透传、单次
调用 10 个文件也没有图片总量的约束，base64 后约 16MB 的请求被模型网关拒绝。

- ``FlashReadFileTool.READ_IMAGE_MAX_BYTES`` 把单图上限收紧到 1MB：超限的 PNG 走
  agent-core 缩小链路转 JPEG，而不是"缩小后重新编码成真彩 PNG 反而变大 3 倍"；
- 单次 ``file_paths`` 调用能附带的图片张数受 ``READ_FILE_MAX_IMAGES_PER_CALL`` 约束，
  超出部分只返回文字说明（不带 ``multimodal``），并在结果里提示分批读取。
"""

from __future__ import annotations

import asyncio
import base64
import io

from openjiuwen.harness.tools.filesystem import ReadFileTool

from jiuwenswarm.agents.harness.flash.tools.flash_read_tool import (
    READ_FILE_MAX_IMAGES_PER_CALL,
    FlashReadFileTool,
)


def _png_data_url(width: int = 64, height: int = 64) -> str:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _image_result(path: str) -> dict:
    return {
        "file_path": path,
        "content": f"Image file read: {path}\nformat: png",
        "type": "image",
        "multimodal": [{"type": "image", "source": "read_file", "data_url": _png_data_url()}],
        "line_count": 2,
        "error": None,
    }


def _stub_reader(monkeypatch, text_paths: set[str] = frozenset(), language: str = "cn"):
    """返回真实构造的 flash read_file 工具，``_read_one_file`` 换成不读磁盘的替身。

    走真实 ``__init__`` 而不是手工拼一个对象：聚合逻辑在真实工具上验证，避免测试
    替身漏掉基类属性（``_card`` 等）而测不到真正的调用路径。
    """

    async def _read_one_file(self, raw_path: str, model_name: str):
        if raw_path in text_paths:
            return {
                "file_path": raw_path,
                "content": "plain text",
                "type": "text",
                "multimodal": [],
                "line_count": 1,
                "error": None,
            }
        return _image_result(raw_path)

    monkeypatch.setattr(FlashReadFileTool, "_read_one_file", _read_one_file)
    return FlashReadFileTool(
        operation=object(),
        language=language,
        agent_id="flash-image-budget-test",
    )


def test_per_image_cap_is_tighter_than_agent_core_default() -> None:
    """flash 的单图上限必须低于 agent-core 的 3.6MB 默认值，否则 PNG 不会转 JPEG。"""

    assert FlashReadFileTool.READ_IMAGE_MAX_BYTES < ReadFileTool.READ_IMAGE_MAX_BYTES
    assert FlashReadFileTool.READ_IMAGE_MAX_BYTES == 1_000_000


def test_read_image_cap_equals_default_window_count() -> None:
    """单次读图名额必须等于窗口张数的出厂默认。

    两者不等时会漂移：名额 > 窗口，读到的图立刻被淘汰却白占一次调用；名额 < 窗口，
    模型被迫多读一轮。窗口默认值改动时此断言先红，提醒同步 READ_FILE_MAX_IMAGES_PER_CALL。
    """

    from jiuwenswarm.agents.harness.common.multimodal.image_budget import (
        DEFAULT_MULTIMODAL_IMAGE_MAX_COUNT,
    )

    assert READ_FILE_MAX_IMAGES_PER_CALL == DEFAULT_MULTIMODAL_IMAGE_MAX_COUNT


def _oversized_png_bytes(width: int = 800, height: int = 800) -> bytes:
    """生成一张"尺寸不超限、编码后超过 1MB 但不到 3.6MB"的 PNG。

    三个条件缺一不可，否则测不到字节上限本身：
    - 必须是噪声而不是纯色 / 渐变：纯色图 ``optimize=True`` 后只有几十 KB，
      "超限"就只剩尺寸一个触发条件；
    - 最长边必须 < 2048：否则会先被 ``READ_IMAGE_MAX_DIMENSION`` 缩小；
    - 体积必须落在 1MB 与 agent-core 的 3.6MB 之间：同时超过两个上限的图在两种
      上限下都会被转码，无法区分到底是哪一个在起作用。
    800×800 噪声图约 1.9MB，与现场的页面图体积相当。
    """

    import random

    from PIL import Image

    rng = random.Random(20261201)
    pixels = bytes(rng.getrandbits(8) for _ in range(width * height * 3))
    buffer = io.BytesIO()
    Image.frombytes("RGB", (width, height), pixels).save(buffer, format="PNG")
    return buffer.getvalue()


def _prepare(raw: bytes, max_bytes: int) -> dict:
    return FlashReadFileTool._prepare_image_read_result(
        "page.png",
        raw,
        enable_image_multimodal=True,
        max_bytes=max_bytes,
        max_dimension=FlashReadFileTool.READ_IMAGE_MAX_DIMENSION,
    )


def test_large_png_is_transcoded_under_per_image_cap() -> None:
    """超过单图上限的 PNG 被转成 JPEG 并压到上限内（而不是原样透传）。"""

    raw = _oversized_png_bytes()
    assert FlashReadFileTool.READ_IMAGE_MAX_BYTES < len(raw) < ReadFileTool.READ_IMAGE_MAX_BYTES
    assert max(800, 800) <= FlashReadFileTool.READ_IMAGE_MAX_DIMENSION

    result = _prepare(raw, FlashReadFileTool.READ_IMAGE_MAX_BYTES)

    assert result["multimodal"], "图片应作为多模态输入附带，而不是退化为纯文字"
    data_url = result["multimodal"][0]["data_url"]
    assert data_url.startswith("data:image/jpeg;base64,"), (
        "超限 PNG 必须转成 JPEG，否则多页文档的页面图会把请求体撑大"
    )
    payload = data_url.partition("base64,")[2]
    assert len(base64.b64decode(payload)) <= FlashReadFileTool.READ_IMAGE_MAX_BYTES


def test_per_image_cap_is_what_triggers_transcode() -> None:
    """同一张图在 agent-core 的 3.6MB 上限下原样透传，证明触发转码的是 1MB 字节上限。

    这是上一用例的反证：若把 ``READ_IMAGE_MAX_BYTES`` 改回 3.6MB（或运行时没用到它），
    下一断言会先失败，而不是靠尺寸缩小蒙混过关。
    """

    raw = _oversized_png_bytes()
    assert len(raw) < ReadFileTool.READ_IMAGE_MAX_BYTES, "前提：这张图不能超过 agent-core 的上限"

    result = _prepare(raw, ReadFileTool.READ_IMAGE_MAX_BYTES)

    data_url = result["multimodal"][0]["data_url"]
    assert data_url.startswith("data:image/png;base64,"), (
        "未超 3.6MB 上限的图应原样发送；若这里被转成 JPEG，说明超限是由尺寸而非字节触发的"
    )
    payload = data_url.partition("base64,")[2]
    assert base64.b64decode(payload) == raw


class _FakeFs:
    """只提供 ``_read_image`` 需要的那一个调用：``read_file(mode="bytes")``。"""

    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    async def read_file(self, file_path: str, mode: str = "text"):
        del file_path, mode
        from types import SimpleNamespace

        from openjiuwen.core.common.exception.codes import StatusCode

        return SimpleNamespace(
            code=StatusCode.SUCCESS.code,
            message="ok",
            data=SimpleNamespace(content=self._raw),
        )


class _FakeOperation:
    def __init__(self, raw: bytes) -> None:
        self._fs = _FakeFs(raw)

    def fs(self) -> _FakeFs:
        return self._fs


def test_read_image_uses_tool_cap_at_runtime() -> None:
    """真实 ``_read_image`` 链路的上限只能来自工具类属性，而不是 agent-core 默认值。

    上面两个用例把 ``max_bytes`` 显式传进 ``_prepare_image_read_result``，只能证明"传
    1MB 会转码"。若生产调用点没读 ``self.READ_IMAGE_MAX_BYTES``（agent-core 改回模块
    默认的 3.6MB，或某个子类没带上这个类属性），它们照样全绿——这正是"常量比较挡不住
    运行时未使用该常量"的缺口。这里从 agent-core 的 ``_read_image`` 入口进来，``max_bytes``
    只可能由 ``self.`` 提供：类属性一旦退回 3.6MB，1.9MB 的图会被原样透传成 PNG。
    """

    raw = _oversized_png_bytes()
    tool = FlashReadFileTool(operation=_FakeOperation(raw))

    result = asyncio.run(tool._read_image("/tmp/page.png", "vision-model"))

    assert result["multimodal"], "图片应作为多模态输入附带，而不是退化为纯文字"
    data_url = result["multimodal"][0]["data_url"]
    assert data_url.startswith("data:image/jpeg;base64,"), (
        "运行时必须用工具自身的 1MB 上限；退回 agent-core 的 3.6MB 时这张图会原样透传"
    )
    assert (
        len(base64.b64decode(data_url.partition("base64,")[2]))
        <= FlashReadFileTool.READ_IMAGE_MAX_BYTES
    )


def test_multi_read_caps_attached_images_per_call(monkeypatch) -> None:
    """单次调用最多附带 ``READ_FILE_MAX_IMAGES_PER_CALL`` 张，其余只返回文字说明。"""

    assert READ_FILE_MAX_IMAGES_PER_CALL <= 8
    tool = _stub_reader(monkeypatch)
    # 用满 MAX_FILES_PER_CALL（10）个路径：文件数上限先于图片名额生效，
    # 11 个路径会被"Cannot read more than 10 files"整体拒绝，测不到名额裁剪。
    paths = [f"/tmp/page_{index:02d}.png" for index in range(1, 11)]

    output = asyncio.run(tool._invoke_multi(paths, "vision-model"))

    assert output.success is True
    files = output.data["files"]
    attached = [item for item in files if item.get("multimodal")]
    text_only = [item for item in files if not item.get("multimodal")]
    assert len(attached) == READ_FILE_MAX_IMAGES_PER_CALL
    assert len(text_only) == len(paths) - READ_FILE_MAX_IMAGES_PER_CALL
    # 超出名额的图不能丢失：保留路径与"分批读取"提示，模型据此发起下一次调用。
    for item in text_only:
        assert "Image file read:" in item["content"]
        assert "图片字节未随本次调用发送" in item["content"]
        assert item["type"] == "image"
        assert item["error"] is None
    assert len(output.data["multimodal"]) == READ_FILE_MAX_IMAGES_PER_CALL
    assert output.data["images_deferred"] == len(text_only)


def test_deferred_note_follows_session_language(monkeypatch) -> None:
    """超出名额的提示按会话语言输出：中文会话不夹英文，英文会话保持英文。

    提示是模型读的正文，不是给前端的展示文本；语言与工具卡描述（``FLASH_READ_DESCRIPTION``）
    不一致时，模型会把同一件事读成两条不同要求（B_16 CR-3）。
    """

    paths = [f"/tmp/page_{index:02d}.png" for index in range(1, 11)]

    def _deferred_contents(tool) -> list[str]:
        output = asyncio.run(tool._invoke_multi(paths, "vision-model"))
        deferred = [item for item in output.data["files"] if not item.get("multimodal")]
        assert deferred, "名额已满，必须产生延迟项"
        return [item["content"] for item in deferred]

    cn_contents = _deferred_contents(_stub_reader(monkeypatch, language="cn"))
    for content in cn_contents:
        assert "图片字节未随本次调用发送" in content
        assert "not attached" not in content

    en_contents = _deferred_contents(_stub_reader(monkeypatch, language="en"))
    for content in en_contents:
        assert "not attached" in content
        assert "图片字节未随本次调用发送" not in content


def test_multi_read_keeps_all_images_when_within_cap(monkeypatch) -> None:
    """名额内（含恰好等于上限）不触发裁剪，行为与修复前一致。"""

    tool = _stub_reader(monkeypatch)
    paths = [f"/tmp/page_{index:02d}.png" for index in range(1, 4)]

    output = asyncio.run(tool._invoke_multi(paths, "vision-model"))

    assert len(output.data["multimodal"]) == 3
    assert all(item.get("multimodal") for item in output.data["files"])
    assert "images_deferred" not in output.data


def test_multi_read_text_files_do_not_consume_image_slots(monkeypatch) -> None:
    """文本文件不占图片名额：混合批次里的图片仍可全部附带。"""

    text_paths = {f"/tmp/note_{index}.txt" for index in range(6)}
    image_paths = [f"/tmp/page_{index:02d}.png" for index in range(3)]
    tool = _stub_reader(monkeypatch, text_paths=text_paths)

    output = asyncio.run(tool._invoke_multi(sorted(text_paths) + image_paths, "vision-model"))

    assert len(output.data["multimodal"]) == 3
    assert all(item.get("multimodal") for item in output.data["files"] if item["type"] == "image")
    assert "images_deferred" not in output.data
