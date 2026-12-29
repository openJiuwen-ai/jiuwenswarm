# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Web File Download Token Manager

提供基于 HMAC 签名的文件下载令牌生成与验证，支持跨进程（AgentServer / Gateway / app_web.py）
无需共享内存即可安全校验。

协议：
- 令牌格式: Base64URL(payload_json) + "." + Hex(HMAC-SHA256)
- 普通下载 payload: path, sid；可选 exp（省略则不过期，用于 send_file_to_user 交付产物）
- Skill 正文图片 / 上传等短期令牌仍携带 exp
- Skill 正文图片 payload: purpose=skill_content_image, name, version, relative_path, exp, sid（无 path）
- 导出资产 payload: 普通下载字段 + purpose=asset_export，下载端点按 purpose 强制校验 exp
- 受管资产令牌额外绑定: asset_id, size, digest, name
- 密钥来源: 环境变量 JIUWENSWARM_FILE_DOWNLOAD_SECRET 或自动生成并写入共享文件
- 密钥文件超过 4096 个字符（去除首尾空白前）时会重新生成密钥，旧令牌随密钥轮换失效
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
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

if TYPE_CHECKING:
    from jiuwenswarm.common.verified_download_assets import (
        VerifiedDownloadAsset,
        VerifiedDownloadAssetOwner,
    )

logger = logging.getLogger(__name__)

_DEFAULT_EXPIRES_SECONDS = 600
_SECRET_ENV_KEY = "JIUWENSWARM_FILE_DOWNLOAD_SECRET"
_SECRET_FILE_NAME = ".file_download_secret"
_SECRET_RECORD_ID = "jiuwenswarm/config/file_download_secret"
_SECRET_RECORD_KIND = "file_download_secret"
_SECRET_LOCK_TIMEOUT = 10.0
_MAX_SECRET_FILE_CHARS = 4096
_DOWNLOAD_HTTP_BASE_ENV_KEY = "JIUWENSWARM_AGENT_DOWNLOAD_HTTP_BASE"
_UPLOAD_HTTP_BASE_ENV_KEY = "JIUWENSWARM_AGENT_UPLOAD_HTTP_BASE"
_LEGACY_HTTP_BASE_ENV_KEY = "JIUWENSWARM_AGENT_HTTP_BASE"
_VERIFIED_ASSET_TOKEN_KIND = "verified_asset_v1"
_LEGACY_TOKEN_KEYS = frozenset({"path", "sid"})
_ROUTED_DOWNLOAD_TOKEN_KEYS = frozenset(
    {"path", "sid", "download_http_base"}
)
_CONTENT_DIGEST_KEY = "digest"
_DIGEST_CHUNK_BYTES = 1024 * 1024
PURPOSE_SKILL_CONTENT_IMAGE = "skill_content_image"
PURPOSE_ASSET_EXPORT = "asset_export"


_EPHEMERAL_SECRETS: dict[str, str] = {}


def _secret_file_path_for_env(env) -> Path:
    workspace = env.get("JIUWENSWARM_WORKSPACE")
    if workspace:
        return Path(workspace) / "config" / _SECRET_FILE_NAME
    data_dir = env.get("JIUWENSWARM_DATA_DIR")
    if data_dir:
        return Path(data_dir) / "config" / _SECRET_FILE_NAME
    return Path.home() / ".jiuwenswarm" / "config" / _SECRET_FILE_NAME


def _get_secret_file_path() -> Path:
    return _secret_file_path_for_env(os.environ)


def _candidate_secret_file_paths(env=None) -> list[Path]:
    env = os.environ if env is None else env
    workspace = env.get("JIUWENSWARM_WORKSPACE")
    if workspace:
        return [Path(workspace) / "config" / _SECRET_FILE_NAME]
    paths: list[Path] = []
    data_dir = env.get("JIUWENSWARM_DATA_DIR")
    if data_dir:
        paths.append(Path(data_dir) / "config" / _SECRET_FILE_NAME)
    legacy = Path.home() / ".jiuwenswarm" / "config" / _SECRET_FILE_NAME
    if legacy not in paths:
        paths.append(legacy)
    return paths


def _security_gateway_available() -> bool:
    try:
        from jiuwenswarm.common.security.security_gateway import security_gateway_enabled

        return bool(security_gateway_enabled())
    except Exception:  # noqa: BLE001 - optional dependency / startup import must stay light
        return False


def _security_gateway_reference() -> str:
    from jiuwenswarm.common.security.security_gateway import reference_for_record

    return reference_for_record(_SECRET_RECORD_ID)


def _load_secret_from_vault() -> str | None:
    if not _security_gateway_available():
        return None
    try:
        from jiuwenswarm.common.security.security_gateway import get_secret

        value = get_secret(
            _security_gateway_reference(),
            field_path="file_download_secret",
        )
    except Exception:  # noqa: BLE001 - missing record is the normal first-run path
        return None
    value = str(value or "").strip()
    return value if len(value) >= 32 else None


def _write_secret_file(secret_file: Path, contents: str) -> bool:
    try:
        secret_file.parent.mkdir(parents=True, exist_ok=True)
        secret_file.write_text(contents, encoding="utf-8")
        os.chmod(secret_file, 0o600)
        return True
    except Exception:  # noqa: BLE001 - callers keep the in-memory secret
        logger.warning("[WebFileDownload] 写入密钥文件失败，使用内存密钥（重启后失效）")
        return False


def _store_secret_in_vault(secret: str) -> str | None:
    try:
        from jiuwenswarm.common.security.security_gateway import put_secret

        return put_secret(
            _SECRET_RECORD_ID,
            secret,
            kind=_SECRET_RECORD_KIND,
            meta={"purpose": "file_download"},
        )
    except Exception as exc:  # noqa: BLE001 - keep file fallback when vault is unavailable
        logger.warning("[WebFileDownload] 写入 security gateway 失败，回退明文密钥文件: %s", exc)
        return None


def _read_secret_file_state(secret_file: Path) -> tuple[str | None, str]:
    """Return ``(secret, state)`` for one secret file.

    States: ``ok``, ``plaintext``, ``missing``, ``invalid`` and
    ``reference_unresolved``.  An unresolved reference must not be treated as
    a missing secret: rotating it would invalidate every previously issued
    download link, so callers keep the file untouched and use an ephemeral
    in-memory secret until the vault is available again.
    """
    try:
        with secret_file.open(encoding="utf-8") as handle:
            contents = handle.read(_MAX_SECRET_FILE_CHARS + 1)
    except FileNotFoundError:
        return None, "missing"
    except Exception:  # noqa: BLE001 - unreadable file is replaced below
        logger.debug("[WebFileDownload] 读取密钥文件失败，将重新生成")
        return None, "invalid"
    if len(contents) > _MAX_SECRET_FILE_CHARS:
        logger.warning("[WebFileDownload] 密钥文件超过 %d 个字符，将重新生成密钥", _MAX_SECRET_FILE_CHARS)
        return None, "invalid"
    existing = contents.strip()
    if existing.startswith("sg://"):
        try:
            from jiuwenswarm.common.security.security_gateway import get_secret

            resolved = get_secret(existing, field_path="file_download_secret").strip()
        except Exception as exc:  # noqa: BLE001 - keep the reference for a later retry
            logger.warning("[WebFileDownload] 密钥引用解析失败: %s", exc)
            return None, "reference_unresolved"
        if len(resolved) >= 32:
            return resolved, "ok"
        logger.warning("[WebFileDownload] 密钥引用内容无效")
        return None, "reference_unresolved"
    if len(existing) >= 32:
        return existing, "plaintext"
    return None, "invalid"


def _load_existing_secret(primary: Path | None = None) -> tuple[str | None, str, Path | None]:
    paths = _candidate_secret_file_paths()
    if primary is not None and primary not in paths:
        paths = [primary, *paths]
    first_state = "missing"
    for path in paths:
        secret, state = _read_secret_file_state(path)
        if state == "missing":
            continue
        if path != primary and state == "reference_unresolved":
            logger.warning(
                "[WebFileDownload] 旧路径密钥引用无法解析，按当前数据根重新初始化: %s",
                path,
            )
            continue
        if state in ("ok", "plaintext", "reference_unresolved"):
            return secret, state, path
        first_state = state
    return None, first_state, None


def _ephemeral_secret(secret_file: Path) -> str:
    key = str(secret_file)
    cached = _EPHEMERAL_SECRETS.get(key)
    if not cached:
        cached = secrets.token_hex(32)
        _EPHEMERAL_SECRETS[key] = cached
    return cached


def _migrate_plaintext_secret(source: Path, target: Path, secret: str) -> None:
    if not _security_gateway_available():
        return
    reference = _store_secret_in_vault(secret)
    if not reference:
        return
    _write_secret_file(target, reference)
    if source != target:
        logger.warning(
            "[WebFileDownload] 旧明文密钥文件属于另一数据根，保留原文件以免其他实例无法解析: %s",
            source,
        )


def _load_or_create_secret_locked(secret_file: Path) -> str:
    existing, state, source = _load_existing_secret(secret_file)
    if state == "ok":
        if source is not None and source != secret_file:
            raw = source.read_text(encoding="utf-8").strip()
            if raw.startswith("sg://"):
                _write_secret_file(secret_file, raw)
        return existing
    if state == "plaintext":
        if existing:
            _migrate_plaintext_secret(source or secret_file, secret_file, existing)
            return existing
    if state == "reference_unresolved":
        logger.warning("[WebFileDownload] 密钥引用暂时无法解析，本次使用内存密钥且不改写文件")
        return _ephemeral_secret(secret_file)

    try:
        secret_file.parent.mkdir(parents=True, exist_ok=True)
    except Exception:  # noqa: BLE001 - keep the file fallback best effort
        logger.debug("[WebFileDownload] 创建密钥目录失败", exc_info=True)

    existing = _load_secret_from_vault()
    if existing:
        if _security_gateway_available():
            _write_secret_file(secret_file, _security_gateway_reference())
        return existing

    new_secret = secrets.token_hex(32)
    if _security_gateway_available():
        reference = _store_secret_in_vault(new_secret)
        if reference:
            _write_secret_file(secret_file, reference)
        else:
            logger.warning("[WebFileDownload] 写入 security gateway 失败，本次使用内存密钥且不写明文")
            return _ephemeral_secret(secret_file)
        return new_secret
    _write_secret_file(secret_file, new_secret)
    return new_secret


def _migrate_plaintext_file_if_present(env=None) -> None:
    secret_file = _secret_file_path_for_env(os.environ if env is None else env)
    existing, state = _read_secret_file_state(secret_file)
    if state != "plaintext" or not existing:
        return
    try:
        import portalocker

        lock_path = secret_file.with_name(secret_file.name + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with portalocker.Lock(str(lock_path), mode="a+", timeout=_SECRET_LOCK_TIMEOUT):
            existing, state = _read_secret_file_state(secret_file)
            if state == "plaintext" and existing:
                _migrate_plaintext_secret(secret_file, secret_file, existing)
    except Exception:  # noqa: BLE001 - env key still wins; migration is best effort
        logger.debug("[WebFileDownload] 迁移环境变量覆盖下的明文密钥文件失败", exc_info=True)


def _load_or_create_secret(secret_file: Path | None = None) -> str:
    secret = os.getenv(_SECRET_ENV_KEY)
    if secret and len(secret) >= 32:
        _migrate_plaintext_file_if_present()
        return secret

    secret_file = secret_file or _get_secret_file_path()
    try:
        import portalocker

        lock_path = secret_file.with_name(secret_file.name + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with portalocker.Lock(str(lock_path), mode="a+", timeout=_SECRET_LOCK_TIMEOUT):
            return _load_or_create_secret_locked(secret_file)
    except Exception:  # noqa: BLE001 - locking is best effort, keep the file fallback
        logger.debug("[WebFileDownload] 获取密钥文件锁失败，降级无锁处理", exc_info=True)
        return _load_or_create_secret_locked(secret_file)


def _read_raw_secret_file(secret_file: Path) -> str | None:
    try:
        with secret_file.open(encoding="utf-8") as handle:
            contents = handle.read(_MAX_SECRET_FILE_CHARS + 1)
    except Exception:  # noqa: BLE001 - missing/unreadable is not a reference
        return None
    if len(contents) > _MAX_SECRET_FILE_CHARS:
        return None
    return contents.strip()


def inject_file_download_secret_env(
    env: dict[str, str], *, create: bool = False
) -> None:
    """Expose the resolved secret to child processes such as Gateway.

    Gateway carries a copy of this module that cannot resolve ``sg://``
    references; passing the plaintext through the environment keeps its
    signing/validation in sync with AgentServer and the Web app.  This helper
    is read-only unless ``create=True``; launchers that may run before the
    workspace is initialized must stay read-only.
    """
    if env.get(_SECRET_ENV_KEY) and len(env[_SECRET_ENV_KEY]) >= 32:
        if create:
            _migrate_plaintext_file_if_present(env)
        return
    try:
        paths = _candidate_secret_file_paths(env)
        for secret_file in paths:
            raw = _read_raw_secret_file(secret_file)
            if raw is None:
                continue
            if raw.startswith("sg://"):
                try:
                    from jiuwenswarm.common.security.security_gateway import get_secret

                    secret = get_secret(raw, field_path="file_download_secret").strip()
                except Exception:  # noqa: BLE001 - do not create a competing secret
                    logger.warning(
                        "[WebFileDownload] 无法解析密钥引用，Gateway 子进程将不会获得下载密钥: %s",
                        secret_file,
                    )
                    if not create or secret_file == paths[0]:
                        return
                    continue
                if len(secret) >= 32:
                    env[_SECRET_ENV_KEY] = secret
                return
            if len(raw) >= 32:
                env[_SECRET_ENV_KEY] = raw
                return
        if not create:
            return
        secret = _load_or_create_secret(secret_file=paths[0])
        if len(secret) >= 32:
            env[_SECRET_ENV_KEY] = secret
    except Exception:  # noqa: BLE001 - env injection is best effort
        logger.debug("[WebFileDownload] 注入下载密钥环境变量失败", exc_info=True)


class WebFileDownloadManager:
    """管理 Web 端文件下载令牌的生成与验证。

    使用 HMAC-SHA256 签名保证令牌不可伪造，
    密钥通过环境变量或共享文件在 AgentServer / Gateway / app_web.py 间共享。
    """

    _instance: WebFileDownloadManager | None = None

    def __init__(
        self,
        secret: str | None = None,
        *,
        asset_owner: VerifiedDownloadAssetOwner | None = None,
    ) -> None:
        self._secret = secret or _load_or_create_secret()
        self._asset_owner = asset_owner

    @classmethod
    def get_instance(cls) -> WebFileDownloadManager:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    def _sign_payload(self, payload: dict[str, Any]) -> str:
        payload_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        payload_b64 = base64.urlsafe_b64encode(payload_json.encode("utf-8")).decode("ascii")
        signature = hmac.new(self._secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{payload_b64}.{signature}"

    def generate_verified_asset_token(
        self,
        asset: VerifiedDownloadAsset,
        *,
        file_name: str,
        session_id: str = "",
    ) -> str:
        """Generate a token bound to one durable verified asset registration."""

        payload = {
            "kind": _VERIFIED_ASSET_TOKEN_KIND,
            "asset_id": asset.asset_id,
            "path": asset.sealed_path.as_posix(),
            "exp": asset.expires_at,
            "size": asset.size_bytes,
            "digest": asset.content_digest,
            "name": Path(file_name).name,
            "sid": session_id,
        }
        from jiuwenswarm.enterprise import is_enterprise

        if is_enterprise():
            from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

            tenant_key = TenantContext.current_tenant_key()
            if not tenant_key:
                raise ValueError("verified download requires tenant context")
            payload["tenant_key"] = tenant_key
        return self._sign_payload(payload)

    def generate_token(
        self,
        file_path: str,
        session_id: str = "",
        expires_in: int | None = None,
        *,
        agent_http_base: str | None = None,
        agent_http_base_key: str = "",
        purpose: str = "",
        content_digest: str = "",
    ) -> str:
        payload: dict[str, Any] = {
            "path": file_path,
            "sid": session_id,
        }
        # expires_in=None：不写入 exp，校验侧视为不过期（send_file 交付产物）。
        if expires_in is not None:
            payload["exp"] = int(time.time()) + int(expires_in)
        # purpose 标记短时效用途（如资产导出）；下载端点据此强制校验 exp。
        # 不传时 payload 与旧格式逐字节一致。
        if purpose:
            payload["purpose"] = str(purpose)
        digest = str(content_digest or "").strip()
        if digest:
            payload[_CONTENT_DIGEST_KEY] = digest
        # AgentOS 下 token 由目标 AgentServer 签发。将部署注入的、可访问该
        # sandbox 的 HTTP bridge 基址随 token 返回，使独立运行的 Web 静态进程
        # 不必持有用户态目录或 AgentOS Router 对象也能代理到正确用户。
        base = str(agent_http_base or "").strip()
        if base and agent_http_base_key:
            payload[agent_http_base_key] = base.rstrip("/")
        return self._sign_payload(payload)


    def generate_skill_content_image_token(
        self, *, name: str, version: str | None, relative_path: str,
        session_id: str, expires_in: int = _DEFAULT_EXPIRES_SECONDS,
    ) -> str:
        sid = str(session_id or "").strip()
        skill_name = str(name or "").strip()
        rel = str(relative_path or "").strip().replace("\\", "/")
        if not sid or not skill_name or not rel:
            raise ValueError("skill_content_image token requires session_id, name and relative_path")
        return self._sign_payload({
            "purpose": PURPOSE_SKILL_CONTENT_IMAGE, "name": skill_name,
            "version": version if version is None else str(version).strip() or None,
            "relative_path": rel, "exp": int(time.time()) + expires_in, "sid": sid,
        })

    def validate_token(self, token: str, *, session_id: str | None = None,
                       check_expiry: bool = True) -> dict[str, Any] | None:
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
            token_kind = payload.get("kind")
            exp = payload.get("exp")
            if token_kind == _VERIFIED_ASSET_TOKEN_KIND and type(exp) not in (int, float):
                return None
            reference_only = token_kind == _VERIFIED_ASSET_TOKEN_KIND and exp == 0
            if check_expiry:
                # 兼容无 exp 字段的交付令牌：不强制过期；有 exp 则严格校验。
                if exp is None and not _is_legacy_no_expiration_payload(payload):
                    return None
                if exp is not None and not reference_only:
                    if not isinstance(exp, (int, float)) or int(exp) < int(time.time()):
                        logger.warning("[WebFileDownload] 令牌已过期")
                        return None
            if session_id is not None and str(session_id).strip():
                if str(payload.get("sid") or "").strip() != str(session_id).strip():
                    return None
            if token_kind not in (None, _VERIFIED_ASSET_TOKEN_KIND):
                return None
            if token_kind == _VERIFIED_ASSET_TOKEN_KIND:
                expires_at = float(payload.get("exp"))
                owner = self._asset_owner
                if owner is None:
                    from jiuwenswarm.common.verified_download_assets import (
                        get_verified_download_asset_owner,
                    )

                    owner = get_verified_download_asset_owner()
                if not owner.is_active(
                    asset_id=str(payload.get("asset_id") or ""),
                    sealed_path=str(payload.get("path") or ""),
                    expires_at=expires_at,
                    size_bytes=int(payload.get("size")),
                    content_digest=str(payload.get("digest") or ""),
                ):
                    return None
            return payload
        except Exception:
            logger.debug("[WebFileDownload] 令牌解析异常", exc_info=True)
            return None

    @staticmethod
    def generate_download_url(
        token: str,
        user_id: str = "",
        *,
        group_id: str = "",
        bot_id: str = "",
    ) -> str:
        """Build ``/file-api/download`` query.

        Enterprise runtime routing needs the full ``group_id``/``bot_id``/``user_id``
        triple on the URL: native ``<a href>`` / bare ``fetch`` cannot send
        ``X-Group-Id`` headers the way ``gatewayFetch`` / OBS upload do.
        """
        query: dict[str, str] = {"token": token}
        for key, value in (
            ("user_id", user_id),
            ("group_id", group_id),
            ("bot_id", bot_id),
        ):
            normalized = str(value or "").strip()
            if normalized:
                query[key] = normalized
        return f"/file-api/download?{urlencode(query)}"


def file_content_digest(file_path: str) -> str:
    """Return sha256 hex of *file_path*, or ``""`` when the file cannot be read."""
    digest = hashlib.sha256()
    try:
        with open(file_path, "rb") as handle:
            while True:
                chunk = handle.read(_DIGEST_CHUNK_BYTES)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _is_legacy_no_expiration_payload(payload: dict[str, Any]) -> bool:
    """Accept persistent download schemas that omit ``exp``.

    Already-issued links keep the path/session shape, with or without the
    AgentOS routing base. A content digest is optional on that same shape so
    a rewritten file receives a new token while older links stay valid.
    """
    keys = set(payload)
    digest = payload.get(_CONTENT_DIGEST_KEY)
    if _CONTENT_DIGEST_KEY in keys:
        if not isinstance(digest, str) or not digest:
            return False
        keys = keys - {_CONTENT_DIGEST_KEY}
    if keys not in {_LEGACY_TOKEN_KEYS, _ROUTED_DOWNLOAD_TOKEN_KEYS}:
        return False
    # Only the path must be non-empty: a token generated without a session
    # carries sid="" by design and must still validate as no-expiration.
    return (
        isinstance(payload.get("path"), str)
        and bool(payload["path"])
        and all(isinstance(payload[key], str) for key in keys)
    )


def generate_file_download_token(
    file_path: str,
    session_id: str = "",
    expires_in: int | None = None,
    purpose: str = "",
    *,
    content_digest: str = "",
) -> str:
    """签发文件下载令牌。

    ``expires_in=None``（默认）表示不过期，供 ``send_file_to_user`` 等持久交付使用；
    需要短期有效时显式传入秒数。``purpose`` 标记短时效用途（如
    ``PURPOSE_ASSET_EXPORT``），下载端点对带 purpose 的令牌强制校验过期。
    ``content_digest`` 写入持久交付令牌，使同一路径的不同内容得到不同令牌。
    """
    return WebFileDownloadManager.get_instance().generate_token(
        file_path,
        session_id,
        expires_in,
        agent_http_base=(
            os.getenv(_DOWNLOAD_HTTP_BASE_ENV_KEY)
            or os.getenv(_LEGACY_HTTP_BASE_ENV_KEY)
        ),
        agent_http_base_key="download_http_base",
        purpose=purpose,
        content_digest=content_digest,
    )


def generate_skill_content_image_token(
    *, name: str, version: str | None, relative_path: str, session_id: str,
    expires_in: int = _DEFAULT_EXPIRES_SECONDS,
) -> str:
    return WebFileDownloadManager.get_instance().generate_skill_content_image_token(
        name=name, version=version, relative_path=relative_path,
        session_id=session_id, expires_in=expires_in,
    )


def generate_file_upload_token(
    target_rel_path: str,
    session_id: str = "",
    expires_in: int = _DEFAULT_EXPIRES_SECONDS,
) -> str:
    """生成文件上传令牌（Phase 2 HTTP bridge 上传端点）。

    payload 的 ``path`` 为**相对用户目录根**（``get_user_workspace_dir()``）
    的目标路径（如 ``agent/workspace/upload.txt`` / ``agent/sessions/<sid>/uploads/x.png``）；
    上传端点校验令牌后按相对路径落盘注入目录，并做目录边界校验。
    """
    return WebFileDownloadManager.get_instance().generate_token(
        str(target_rel_path),
        session_id,
        expires_in,
        # Uploads use a dedicated listener (normally WS port + 1).  The
        # download/WS base must never be embedded as an upload target.
        agent_http_base=os.getenv(_UPLOAD_HTTP_BASE_ENV_KEY),
        agent_http_base_key="upload_http_base",
    )


def validate_file_download_token(
    token: str, *, session_id: str | None = None, check_expiry: bool = True,
) -> dict[str, Any] | None:
    return WebFileDownloadManager.get_instance().validate_token(
        token, session_id=session_id, check_expiry=check_expiry,
    )


# Download responses must not inherit host-specific MIME mappings: on Windows
# mimetypes.guess_type() reads the registry, where browsers commonly register
# .zip as the legacy application/x-zip-compressed, while clients whitelist the
# canonical type. Pin the formats whose wire type must stay stable.
_CANONICAL_DOWNLOAD_MIME_TYPES = {
    ".zip": "application/zip",
}


def guess_download_mime_type(file_name: str) -> str:
    """Return the declared MIME type for a downloaded file name.

    Formats pinned in ``_CANONICAL_DOWNLOAD_MIME_TYPES`` ignore the platform
    table; everything else falls back to ``mimetypes.guess_type``.
    """
    name = str(file_name or "")
    canonical = _CANONICAL_DOWNLOAD_MIME_TYPES.get(Path(name).suffix.lower())
    if canonical:
        return canonical

    import mimetypes

    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def build_file_download_info(
    file_path: str,
    file_name: str,
    session_id: str = "",
    expires_in: int | None = None,
    user_id: str = "",
    purpose: str = "",
) -> dict[str, Any]:
    """构建可投递的文件下载信息。

    默认签发不过期令牌（``expires_in=None``），与 ``send_file_to_user`` 产物语义一致。
    """
    token = generate_file_download_token(
        file_path,
        session_id,
        expires_in,
        purpose,
        content_digest=file_content_digest(file_path),
    )
    download_url = WebFileDownloadManager.get_instance().generate_download_url(token, user_id)

    file_size = 0
    try:
        file_size = os.path.getsize(file_path)
    except OSError:
        pass

    mime_type = guess_download_mime_type(file_name)

    return {
        "name": file_name,
        "size": file_size,
        "mime_type": mime_type,
        "download_url": download_url,
        "download_token": token,
    }


def build_verified_asset_download_info(
    asset: VerifiedDownloadAsset,
    file_name: str,
    session_id: str = "",
    user_id: str = "",
    group_id: str = "",
    bot_id: str = "",
) -> dict[str, Any]:
    """Build download metadata whose token is backed by a staged asset."""

    manager = WebFileDownloadManager.get_instance()
    token = manager.generate_verified_asset_token(
        asset,
        file_name=file_name,
        session_id=session_id,
    )
    mime_type = guess_download_mime_type(file_name)
    # Prefer explicit args; enterprise export/send_file often omit them and
    # expect the bound TenantContext triple on the short-lived download URL.
    if not (str(group_id or "").strip() and str(bot_id or "").strip() and str(user_id or "").strip()):
        try:
            from jiuwenswarm.enterprise import is_enterprise
            from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

            if is_enterprise():
                bound_group, bound_bot, bound_user = TenantContext.current_triple()
                group_id = str(group_id or "").strip() or bound_group
                bot_id = str(bot_id or "").strip() or bound_bot
                user_id = str(user_id or "").strip() or bound_user
        except Exception:  # noqa: BLE001 — identity enrichment must not break signing
            logger.warning(
                "[WebFileDownload] 下载 URL 路由三元组补齐失败，URL 将缺少 group/bot/user",
                exc_info=True,
            )

    return {
        "name": Path(file_name).name,
        "size": asset.size_bytes,
        "mime_type": mime_type,
        "download_url": manager.generate_download_url(
            token, user_id, group_id=group_id, bot_id=bot_id
        ),
        "download_token": token,
    }
