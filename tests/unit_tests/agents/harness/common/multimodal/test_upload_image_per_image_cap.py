# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""对话上传图片的单图上限与 read_file 路径对齐。

回归焦点：上传路径的 ``_MAX_VISION_INLINE_IMAGE_BYTES`` 此前是 10MB，而 ``read_file``
路径收紧到 1MB——同一个会话里直接上传的图片仍可按 10MB 进入请求，base64 后约 13MB，
一张图就可能让模型网关返回 413。两条路径的上传图都进入同一次模型请求，上限必须同值。

上传图经 ``_image_data_uri_from_path`` 缩小后写入历史，再由发送侧字节预算计量。
"""

from __future__ import annotations

import base64
import io

from jiuwenswarm.agents.harness.common.multimodal import image_processing
from jiuwenswarm.agents.harness.flash.tools.flash_read_tool import FlashReadFileTool


def _noise_png(width: int, height: int) -> bytes:
    """不可压缩的噪声图：体积由像素数决定，不受内容影响。"""

    import random

    from PIL import Image

    rng = random.Random(20261201)
    pixels = bytes(rng.getrandbits(8) for _ in range(width * height * 3))
    buffer = io.BytesIO()
    Image.frombytes("RGB", (width, height), pixels).save(buffer, format="PNG")
    return buffer.getvalue()


def test_upload_and_read_file_per_image_caps_are_equal() -> None:
    """两条路径的单图上限必须同值，否则上传图仍可绕过 read_file 的收紧。"""

    assert (
        image_processing._MAX_VISION_INLINE_IMAGE_BYTES
        == FlashReadFileTool.READ_IMAGE_MAX_BYTES
        == 1_000_000
    )


def test_uploaded_image_is_shrunk_under_per_image_cap(tmp_path) -> None:
    """超过单图上限的上传图被压缩到上限内，而不是原样进入请求。"""

    raw = _noise_png(800, 800)  # 约 1.9MB：超过 1MB，未超最长边
    assert len(raw) > image_processing._MAX_VISION_INLINE_IMAGE_BYTES
    path = tmp_path / "upload.png"
    path.write_bytes(raw)

    data_url = image_processing._image_data_uri_from_path(str(path), "image/png")

    assert data_url.startswith("data:image/"), "图片应被缩小后附带，而不是退化为空"
    payload = data_url.partition("base64,")[2]
    sent = base64.b64decode(payload)
    assert len(sent) <= image_processing._MAX_VISION_INLINE_IMAGE_BYTES


def test_small_uploaded_image_is_sent_as_is(tmp_path) -> None:
    """未超上限的上传图原样发送，不被无谓转码。"""

    raw = _noise_png(300, 300)  # 约 0.27MB
    path = tmp_path / "small.png"
    path.write_bytes(raw)

    data_url = image_processing._image_data_uri_from_path(str(path), "image/png")

    assert data_url.startswith("data:image/png;base64,")
    assert base64.b64decode(data_url.partition("base64,")[2]) == raw
