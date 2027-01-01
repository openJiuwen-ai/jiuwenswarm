# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``/file-api/assets`` 上传暂存 HTTP 面：multipart 上传 → 本地暂存路径，
以及导入失败/终止后的显式回收（``/file-api/assets/upload-discard``）。

前端先把资产包 POST 到 upload-temp 拿到 ``{path}``，再调 ``assets.import
{path, kind?}`` 完成导入；导入未消费的暂存包由前端 discard 显式回收，
TTL 回收仅兜底（#8399）。与技能上传（/file-api/skills/upload-temp）
同构，但按统一资产契约收敛错误码：

- 只接受 ``.zip``（统一资产包格式），非法文件名按 ASSET_UNSAFE_PATH 拒绝；
- 可选 ``kind`` 字段在上传期即做契约层归一化校验，未知 kind 快速失败；
- 每次上传落独立子目录（同名不冲突），路径仅位于受控上传根内；
- 上传前顺带对上传根做 TTL 回收（兜底清理孤儿文件）；
- 包体大小按安全归档层 zip 上限复核（HTTP 层已按 Content-Length 预检）。

文件名/格式/体积防护与暂存落位由 ``staging.store_staged_package`` 与
``assets.stage_local``（桌面本机路径复制）共享同一实现，本模块只保留
multipart 解包与 HTTP 状态码映射。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from jiuwenswarm.common.multipart_form import MultipartParseError, parse_multipart_form
from jiuwenswarm.common.safe_archive import ArchiveLimits
from jiuwenswarm.server.runtime.assets.contract import normalize_asset_kind
from jiuwenswarm.server.runtime.assets.errors import (
    AssetError,
    AssetErrorCode,
    asset_http_error_body,
    asset_http_error_status,
)
from jiuwenswarm.server.runtime.assets.staging import (
    discard_staged_package,
    store_staged_package,
)

logger = logging.getLogger(__name__)

# 请求体上限：zip 包上限 50MB + 2MB multipart 封装余量。HTTP 层按
# Content-Length 预检，避免超大 body 整读进内存；handler 再按实际字节复核。
MAX_ASSETS_UPLOAD_BYTES = ArchiveLimits().zip_bytes + 2 * 1024 * 1024

# discard 请求体上限：只含一个路径，超出即拒绝。
MAX_ASSETS_DISCARD_BYTES = 64 * 1024


def _reject(
    code: str,
    message: str,
    *,
    detail_key: str = "",
    detail_params: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    return asset_http_error_status(code), asset_http_error_body(
        code, message, detail_key=detail_key, detail_params=detail_params
    )


def handle_assets_upload_temp_http(
    *,
    content_type: str,
    body: bytes,
    limits: ArchiveLimits = ArchiveLimits(),
) -> tuple[int, dict[str, Any]]:
    """保存上传的资产包，返回 ``200 {"path": ...}`` 供 assets.import 使用。"""
    try:
        try:
            fields = parse_multipart_form(content_type, body)
        except MultipartParseError as exc:
            return _reject(AssetErrorCode.INVALID_PACKAGE, str(exc))

        kind_raw = fields.get("kind")
        if kind_raw is not None and str(kind_raw).strip():
            try:
                normalize_asset_kind(kind_raw)
            except ValueError as exc:
                return _reject(AssetErrorCode.INVALID_PACKAGE, str(exc))

        file_field = fields.get("file")
        if not isinstance(file_field, dict) or not isinstance(
            file_field.get("content"), (bytes, bytearray)
        ):
            return _reject(AssetErrorCode.INVALID_PACKAGE, "缺少 file 字段")
        # 防护与落位走公共暂存核心（与 assets.stage_local 同一实现）；
        # 契约拒绝在此映射状态码，写入故障仍由外层兜底为 500。
        content = bytes(file_field["content"])
        try:
            dest = store_staged_package(
                filename=file_field.get("filename"),
                size_bytes=len(content),
                write=lambda target: target.write_bytes(content),
                limits=limits,
            )
        except AssetError as exc:
            return _reject(
                exc.code,
                exc.message,
                detail_key=exc.detail_key,
                detail_params=exc.detail_params,
            )
        # as_posix：Windows 服务端的暂存路径也统一正斜杠形态，契约层
        # （parse_import_params）按反斜杠非法拒绝，POSIX 上两者等价。
        return 200, {"path": dest.as_posix()}
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        logger.exception("[assets_upload_http] temporary upload failed: %s", exc)
        return 500, asset_http_error_body("INTERNAL_ERROR", str(exc))


def handle_assets_upload_discard_http(*, body: bytes) -> tuple[int, dict[str, Any]]:
    """处理 ``POST /file-api/assets/upload-discard``，回收上传暂存子目录。

    与技能上传的 discard 同构：请求体 ``{"path": ...}``，两阶段导入失败或
    终止后由前端显式调用。路径不在受控上传根布局内按幂等未命中处理
    （``discarded=false``），不暴露校验细节；请求体非法按 400 拒绝。
    """
    if len(body) > MAX_ASSETS_DISCARD_BYTES:
        return _reject(AssetErrorCode.LIMIT_EXCEEDED, "请求体超过限制")
    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except ValueError:
        return _reject(AssetErrorCode.INVALID_PACKAGE, "请求体不是合法 JSON")
    try:
        path_value = payload.get("path") if isinstance(payload, dict) else None
        if not isinstance(path_value, str):
            return _reject(AssetErrorCode.UNSAFE_PATH, "缺少 path 字段")
        return 200, {"ok": True, "discarded": discard_staged_package(path_value)}
    except (OSError, RuntimeError, TypeError) as exc:
        # 与 upload-temp 同一外层兜底：discard_staged_package 已收敛路径
        # 校验内的 OSError，此处覆盖上传根解析/建目录等环境侧故障。
        logger.exception("[assets_upload_http] discard failed: %s", exc)
        return 500, asset_http_error_body("INTERNAL_ERROR", str(exc))
