# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""原生图片输入的单次请求预算常量（发送侧字节预算的单一事实源）。

模型网关对单次请求体有上限，``read_file`` 读入的多张大图 base64 后可能超过上限，
整轮请求被拒绝。这里给单次请求的图片总字节一个非 0 的出厂上限，并统一各装配点在
配置缺项时的回落值——缺项若回落到 0（不限），等于默认没有请求体字节闸门。

这里只定义**默认值**；``0`` 仍是合法的用户显式取值（语义为不限，见 S_22 N5），用户
在 ``react.multimodal_image_budget`` 显式写 0 时不被这里覆盖。
"""

from __future__ import annotations

# 单次请求允许携带的图片总字节数（按图片原字节计，base64 后约为其 4/3）。
# 取值依据：6MB → base64 约 8MB，低于线上已验证可通过的请求体大小（约 13MB），
# 且留有余量应对网关上限调整。
DEFAULT_MULTIMODAL_IMAGE_TOTAL_BYTES = 6 * 1024 * 1024

# 单次请求允许携带的图片张数。必须与 ``FlashReadFileTool.READ_FILE_MAX_IMAGES_PER_CALL``
# 相等：read_file 单次最多附带这么多张，窗口也只保留这么多张——"读到的都能看到"。
DEFAULT_MULTIMODAL_IMAGE_MAX_COUNT = 8


def resolve_multimodal_image_total_bytes(value: object) -> int:
    """把配置值归一为字节预算：``None`` / 负数回落到出厂默认，``0`` 保持不限。

    三个装配点（``config_specs._multimodal_image_rail_params``、
    ``model_factory._build_multimodal_image_rail``、deep / code adapter 的 rail 参数）
    都经此函数，避免某一路径用 ``.get(key, 0)`` 把缺项当成"不限"。
    """

    if value is None:
        return DEFAULT_MULTIMODAL_IMAGE_TOTAL_BYTES
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return DEFAULT_MULTIMODAL_IMAGE_TOTAL_BYTES
    if parsed < 0:
        return DEFAULT_MULTIMODAL_IMAGE_TOTAL_BYTES
    return parsed


def resolve_multimodal_image_max_count(value: object) -> int:
    """把配置值归一为张数预算：``None`` / 负数回落到出厂默认，``0`` 保持不限。

    与字节预算同理：张数缺项不能当成"不限"。flash ``read_file`` 的单次图片名额是固定
    常量，窗口张数若在缺项时变成不限，两者就会漂移（工具一次读 8 张，窗口却无上限，
    或反过来窗口裁到比 8 更少）。
    """

    if value is None:
        return DEFAULT_MULTIMODAL_IMAGE_MAX_COUNT
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return DEFAULT_MULTIMODAL_IMAGE_MAX_COUNT
    if parsed < 0:
        return DEFAULT_MULTIMODAL_IMAGE_MAX_COUNT
    return parsed


__all__ = [
    "DEFAULT_MULTIMODAL_IMAGE_MAX_COUNT",
    "DEFAULT_MULTIMODAL_IMAGE_TOTAL_BYTES",
    "resolve_multimodal_image_max_count",
    "resolve_multimodal_image_total_bytes",
]
