# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""WebP/GIF 发送前转 PNG，规避模型网关图片内容安全审核 403。

上游 MaaS 对 data:image/webp 返回 403 "Input image may contain sensitive
information" 且无摘图降级，整轮任务中断。收敛点：``_shrink_image_local``
转码后走既有 PNG 缩小链路；``shrink_image`` 的 core 出口统一兜底转 PNG。
"""

from __future__ import annotations

import base64
import io
from pathlib import Path

from PIL import Image

from jiuwenswarm.agents.harness.common.multimodal import image_processing


def _decode_data_uri(data_uri: str) -> bytes:
    assert data_uri.startswith("data:image/png;base64,")
    return base64.b64decode(data_uri.partition("base64,")[2])


def _save(tmp_path: Path, name: str, mode: str, fmt: str, size=(40, 30)) -> Path:
    path = tmp_path / name
    color = (200, 30, 30) if mode == "RGB" else None
    Image.new(mode, size, color).save(path, fmt)
    return path


def test_webp_inlined_as_png(tmp_path: Path) -> None:
    path = _save(tmp_path, "ref.webp", "RGB", "WEBP")

    data_uri = image_processing._image_data_uri_from_path(str(path), "image/webp")

    assert data_uri.startswith("data:image/png;base64,")
    with Image.open(io.BytesIO(_decode_data_uri(data_uri))) as image:
        assert image.format == "PNG"
        assert image.size == (40, 30)


def test_webp_alpha_channel_preserved(tmp_path: Path) -> None:
    path = tmp_path / "alpha.webp"
    Image.new("RGBA", (20, 20), (0, 255, 0, 128)).save(path, "WEBP")

    data_uri = image_processing._image_data_uri_from_path(str(path), "image/webp")

    with Image.open(io.BytesIO(_decode_data_uri(data_uri))) as image:
        assert image.mode == "RGBA"
        assert image.getpixel((0, 0))[3] == 128


def test_gif_inlined_as_png(tmp_path: Path) -> None:
    path = tmp_path / "anim.gif"
    Image.new("P", (10, 10)).save(path, "GIF")

    data_uri = image_processing._image_data_uri_from_path(str(path), "image/gif")

    assert data_uri.startswith("data:image/png;base64,")


def test_png_bytes_pass_through_unchanged(tmp_path: Path) -> None:
    path = _save(tmp_path, "ref.png", "RGB", "PNG")
    raw = path.read_bytes()

    data_uri = image_processing._image_data_uri_from_path(str(path), "image/png")

    assert data_uri == "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


def test_jpeg_bytes_pass_through_unchanged(tmp_path: Path) -> None:
    path = _save(tmp_path, "ref.jpg", "RGB", "JPEG")
    raw = path.read_bytes()

    data_uri = image_processing._image_data_uri_from_path(str(path), "image/jpeg")

    assert data_uri == "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")


def test_corrupt_webp_is_skipped(tmp_path: Path) -> None:
    path = tmp_path / "broken.webp"
    path.write_bytes(b"not an image")

    assert image_processing._image_data_uri_from_path(str(path), "image/webp") == ""


def test_missing_file_returns_empty(tmp_path: Path) -> None:
    assert image_processing._image_data_uri_from_path(str(tmp_path / "nope.webp"), "image/webp") == ""


def test_unsupported_mime_not_inlined(tmp_path: Path) -> None:
    path = _save(tmp_path, "ref.bmp", "RGB", "BMP")

    assert image_processing._image_data_uri_from_path(str(path), "image/bmp") == ""


def test_large_webp_transcoded_and_shrunk_under_cap(tmp_path: Path) -> None:
    """超 1MB 的 webp 转 PNG 后仍走既有缩小链路，压到单图上限内。"""

    import random

    rng = random.Random(20261208)
    pixels = bytes(rng.getrandbits(8) for _ in range(800 * 800 * 3))
    path = tmp_path / "big.webp"
    Image.frombytes("RGB", (800, 800), pixels).save(path, "WEBP", quality=100)

    data_uri = image_processing._image_data_uri_from_path(str(path), "image/webp")

    assert data_uri.startswith("data:image/png;base64,")
    sent = _decode_data_uri(data_uri)
    assert len(sent) <= image_processing._MAX_VISION_INLINE_IMAGE_BYTES


def test_core_shrink_webp_output_converged_to_png(tmp_path: Path, monkeypatch) -> None:
    """core 缩小链路原样透传 webp 时，shrink_image 出口兜底转 PNG。"""

    import sys
    import types

    path = _save(tmp_path, "ref.webp", "RGB", "WEBP")
    raw_uri = "data:image/webp;base64," + base64.b64encode(path.read_bytes()).decode("ascii")

    # 锁定版本的 agent-core 可能尚无 image_shrink 模块；注入假模块模拟 core 透传 webp。
    module_name = "openjiuwen.harness.tools.multimodal.image_shrink"
    fake = types.ModuleType(module_name)
    fake.shrink_image_to_data_uri = lambda *a, **k: raw_uri
    monkeypatch.setitem(sys.modules, module_name, fake)

    data_uri = image_processing.shrink_image(
        str(path),
        max_bytes=image_processing._MAX_VISION_INLINE_IMAGE_BYTES,
        max_dimension=image_processing._MAX_VISION_INLINE_IMAGE_DIMENSION,
    )

    assert data_uri.startswith("data:image/png;base64,")


def test_core_shrink_near_cap_webp_png_stays_within_limits(tmp_path: Path, monkeypatch) -> None:
    """core 透传接近 1MB 的 webp：转 PNG 膨胀后仍须压回 max_bytes / max_dimension 内。

    回归点：_ensure_png_data_uri 若只做无损重编码不走缩小链路，
    照片类 webp 转 PNG 会膨胀数倍，击穿单图 1MB 闸门（B_16 的 413 根因）。
    """

    import random
    import sys
    import types

    rng = random.Random(20261208)
    pixels = bytes(rng.getrandbits(8) for _ in range(1200 * 900 * 3))
    path = tmp_path / "photo.webp"
    Image.frombytes("RGB", (1200, 900), pixels).save(path, "WEBP", quality=90)
    raw = path.read_bytes()
    assert len(raw) <= image_processing._MAX_VISION_INLINE_IMAGE_BYTES

    raw_uri = "data:image/webp;base64," + base64.b64encode(raw).decode("ascii")
    module_name = "openjiuwen.harness.tools.multimodal.image_shrink"
    fake = types.ModuleType(module_name)
    fake.shrink_image_to_data_uri = lambda *a, **k: raw_uri
    monkeypatch.setitem(sys.modules, module_name, fake)

    data_uri = image_processing.shrink_image(
        str(path),
        max_bytes=image_processing._MAX_VISION_INLINE_IMAGE_BYTES,
        max_dimension=image_processing._MAX_VISION_INLINE_IMAGE_DIMENSION,
    )

    assert data_uri.startswith("data:image/png;base64,")
    sent = _decode_data_uri(data_uri)
    assert len(sent) <= image_processing._MAX_VISION_INLINE_IMAGE_BYTES
    with Image.open(io.BytesIO(sent)) as image:
        assert max(image.size) <= image_processing._MAX_VISION_INLINE_IMAGE_DIMENSION


def test_ensure_png_data_uri_passthrough_for_png() -> None:
    uri = "data:image/png;base64,aGVsbG8="
    assert image_processing._ensure_png_data_uri(
        uri,
        max_bytes=image_processing._MAX_VISION_INLINE_IMAGE_BYTES,
        max_dimension=image_processing._MAX_VISION_INLINE_IMAGE_DIMENSION,
    ) == uri


def test_ensure_png_data_uri_corrupt_webp_returns_empty() -> None:
    uri = "data:image/webp;base64," + base64.b64encode(b"not an image").decode("ascii")
    assert image_processing._ensure_png_data_uri(
        uri,
        max_bytes=image_processing._MAX_VISION_INLINE_IMAGE_BYTES,
        max_dimension=image_processing._MAX_VISION_INLINE_IMAGE_DIMENSION,
    ) == ""