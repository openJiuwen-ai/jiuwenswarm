# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Web File Download Token Manager

提供基于 HMAC 签名的文件下载令牌生成与验证，支持跨进程（AgentServer / Gateway / app_web.py）
无需共享内存即可安全校验。

协议：
- 令牌格式: Base64URL(payload_json) + "." + Hex(HMAC-SHA256)
- payload 包含: path, sid；可选 exp、name
- ``expires_in=None``（默认）不写 exp → 不过期，供 send_file_to_user 交付产物
- 短期用途显式传入 expires_in 秒数
- 密钥来源: 环境变量 JIUWENSWARM_FILE_DOWNLOAD_SECRET 或自动生成并写入共享文件
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any

from jiuwenswarm.common.utils import get_user_workspace_dir

logger = logging.getLogger(__name__)

_DEFAULT_EXPIRES_SECONDS = 600
_SECRET_ENV_KEY = "JIUWENSWARM_FILE_DOWNLOAD_SECRET"
_SECRET_FILE_NAME = ".file_download_secret"


def _get_secret_file_path() -> Path:
    workspace = os.getenv("JIUWENSWARM_WORKSPACE")
    if workspace:
        return Path(workspace) / "config" / _SECRET_FILE_NAME
    return get_user_workspace_dir() / "config" / _SECRET_FILE_NAME


def _load_or_create_secret() -> str:
    secret = os.getenv(_SECRET_ENV_KEY)
    if secret and len(secret) >= 32:
        return secret

    secret_file = _get_secret_file_path()
    try:
        if secret_file.exists():
            existing = secret_file.read_text(encoding="utf-8").strip()
            if existing and len(existing) >= 32:
                return existing
    except Exception:
        logger.debug("[WebFileDownload] 读取密钥文件失败，将重新生成")

    new_secret = secrets.token_hex(32)
    try:
        secret_file.parent.mkdir(parents=True, exist_ok=True)
        secret_file.write_text(new_secret, encoding="utf-8")
        os.chmod(secret_file, 0o600)
    except Exception:
        logger.warning("[WebFileDownload] 写入密钥文件失败，使用内存密钥（重启后失效）")

    return new_secret


class WebFileDownloadManager:
    """管理 Web 端文件下载令牌的生成与验证。

    使用 HMAC-SHA256 签名保证令牌不可伪造，
    密钥通过环境变量或共享文件在 AgentServer / Gateway / app_web.py 间共享。
    """

    _instance: WebFileDownloadManager | None = None

    def __init__(self, secret: str | None = None) -> None:
        self._secret = secret or _load_or_create_secret()

    @classmethod
    def get_instance(cls) -> WebFileDownloadManager:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    def generate_token(
        self,
        file_path: str,
        session_id: str = "",
        expires_in: int | None = None,
        *,
        file_name: str = "",
    ) -> str:
        payload: dict[str, Any] = {
            "path": file_path,
            "sid": session_id,
        }
        # expires_in=None：不写入 exp，校验侧视为不过期（send_file 交付产物）。
        if expires_in is not None:
            payload["exp"] = int(time.time()) + int(expires_in)
        # 磁盘可能落成 ``{ts}_{name}``；展示/下载名单独进 token，供 Content-Disposition 使用。
        clean_name = str(file_name or "").strip()
        if clean_name:
            payload["name"] = clean_name
        payload_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        payload_b64 = base64.urlsafe_b64encode(
            payload_json.encode("utf-8")
        ).decode("ascii")
        signature = hmac.new(
            self._secret.encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        return f"{payload_b64}.{signature}"

    def validate_token(
        self,
        token: str,
        *,
        check_expiry: bool = True,
    ) -> dict[str, Any] | None:
        try:
            parts = token.split(".")
            if len(parts) != 2:
                return None
            payload_b64, signature = parts
            expected_sig = hmac.new(
                self._secret.encode("utf-8"),
                payload_b64.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
            if not hmac.compare_digest(signature, expected_sig):
                logger.warning("[WebFileDownload] 令牌签名校验失败")
                return None
            payload_json = base64.urlsafe_b64decode(payload_b64).decode("utf-8")
            payload = json.loads(payload_json)
            if not isinstance(payload, dict):
                return None
            if check_expiry:
                # 无 exp：不过期；有 exp：严格校验（对齐 develop 交付语义）。
                exp = payload.get("exp")
                if exp is not None:
                    if not isinstance(exp, (int, float)) or int(exp) < int(time.time()):
                        logger.info(
                            "[WebFileDownload] 令牌已过期: path=%s",
                            payload.get("path"),
                        )
                        return None
            return payload
        except Exception:
            logger.debug("[WebFileDownload] 令牌解析异常", exc_info=True)
            return None

    @staticmethod
    def generate_download_url(token: str) -> str:
        return f"/file-api/download?token={token}"


def generate_file_download_token(
    file_path: str,
    session_id: str = "",
    expires_in: int | None = None,
    *,
    file_name: str = "",
) -> str:
    """签发文件下载令牌。

    ``expires_in=None``（默认）表示不过期，供 ``send_file_to_user`` 等持久交付使用；
    需要短期有效时显式传入秒数。
    """
    return WebFileDownloadManager.get_instance().generate_token(
        file_path, session_id, expires_in, file_name=file_name
    )


def validate_file_download_token(
    token: str,
    *,
    check_expiry: bool = True,
) -> dict[str, Any] | None:
    return WebFileDownloadManager.get_instance().validate_token(
        token, check_expiry=check_expiry
    )


def build_file_download_info(
    file_path: str,
    file_name: str,
    session_id: str = "",
    expires_in: int | None = None,
) -> dict[str, Any]:
    """构建可投递的文件下载信息。

    默认签发不过期令牌（``expires_in=None``），与 ``send_file_to_user`` 产物语义一致。
    """
    token = generate_file_download_token(
        file_path, session_id, expires_in, file_name=file_name
    )
    download_url = WebFileDownloadManager.get_instance().generate_download_url(token)

    file_size = 0
    mime_type = "application/octet-stream"
    try:
        file_size = os.path.getsize(file_path)
    except OSError:
        pass

    import mimetypes

    guessed_type, _ = mimetypes.guess_type(file_name)
    if guessed_type:
        mime_type = guessed_type

    info: dict[str, Any] = {
        "name": file_name,
        "size": file_size,
        "mime_type": mime_type,
        "download_url": download_url,
        "download_token": token,
    }
    if expires_in is not None:
        info["expires_at"] = int(time.time()) + int(expires_in)
    return info
