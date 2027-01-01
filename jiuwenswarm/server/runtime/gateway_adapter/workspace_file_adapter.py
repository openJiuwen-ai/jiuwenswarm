"""WorkspaceFileAdapter：工作区与文件域用户业务适配器。

复用 ``server/runtime/attachments``（媒体/文档附件中立工具）与
``common/utils`` 目录门面；本适配器只读写当前 AgentServer 注入目录。

覆盖：
- ``media.persist``：浏览器上传图片 base64 解码后落盘
  ``agent/sessions/<sid>/uploads``（复用 ``normalize_chat_media_attachments``）；
- ``media.discard``：删除尚未发送的会话 uploads 副本（只允许该目录内的普通文件）；
- ``document.persist`` / ``document.formats``：文档本地路径黑名单校验与格式
  列表（复用 ``persist_and_parse_documents`` / ``forbidden_formats``，不落盘）；
- ``path.select_directory`` / ``path.select_files``：**注入目录内枚举**（决策 D3）。
  目录选择在注入 workspace 根内解析/校验并返回 AgentServer 侧绝对路径；
  文件选择枚举注入目录下可上传文件元数据（不含 base64，避免大帧压垮
  WebSocket；小附件内容经 E2A 或受认证 HTTP bridge 传输）；
- ``file.import_url``：chat.send 上行外部 url 文件由 AgentServer 下载落盘；
- ``file.upload_chunk``：分块上传（受认证 HTTP bridge 大文件传输）；
- ``im.file_persist``：IM 平台附件落盘（Gateway 下载字节后经 E2A 交
  AgentServer 落盘注入目录，Gateway 不直写用户目录）；
- ``workspace.quota_policy.refresh``：Gateway 策略投影变更后强制重载本进程
  ``workspace_quota_policy`` 缓存（Front 转发到 Worker）。
  文件导入/上传在门禁前按 TTL 兜底刷新同一缓存，避免通知失败后继续用过期策略。
"""

from __future__ import annotations

import asyncio
import base64
import logging
import mimetypes
import os
import stat
import tempfile
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Final

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.paths import (
    get_agent_sessions_dir,
    get_agent_workspace_dir,
    get_user_workspace_dir,
)
from jiuwenswarm.agents.harness.common.tools.web_file_download import is_path_within_user_dirs
from jiuwenswarm.server.runtime.attachments.document_attachments import (
    forbidden_formats,
    persist_and_parse_documents,
)
from jiuwenswarm.server.runtime.attachments.media_attachments import (
    discard_session_upload,
    normalize_chat_media_attachments,
)
from jiuwenswarm.server.runtime.attachments.upload_storage import (
    atomic_write_unique,
    safe_session_dirname,
    unique_upload_path,
)
from jiuwenswarm.server.runtime.gateway_adapter.base import (
    GatewayAdapter,
    build_error_response,
)

logger = logging.getLogger(__name__)

#: 文件枚举（path.select_files）排除的隐藏前缀
_HIDDEN_PREFIXES: Final[tuple[str, ...]] = (".", "_")
#: 文件枚举最多返回的条目数（防御性上限）
_SELECT_FILES_LIMIT: Final[int] = 200

_IMAGE_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".gif", ".jfif"}
)
#: ``path.select_files`` 的图片会经 E2A 返回 base64。保持原始内容不超过 4MB，
#: 避免 4/3 膨胀后超过内部 WebSocket 的 8MB 帧上限。
_SELECT_IMAGE_MAX_BYTES: Final[int] = 4 * 1024 * 1024
# Keep base64 + E2A envelope well below the internal 8 MiB frame limit.
_VERIFIED_DOWNLOAD_CHUNK_MAX_BYTES: Final[int] = 512 * 1024
#: workspace.download 走 E2A content_b64 的原始字节上限（与 Gateway
#: ``E2A_PAYLOAD_MAX_BYTES`` 对齐）。更大文件改签发 verified download token，
#: 由 ``/file-api/download`` 分块拉取，避免单帧 PayloadTooBig 打断内部 WS。
_WORKSPACE_E2A_INLINE_MAX_BYTES: Final[int] = 4 * 1024 * 1024
_WORKSPACE_DOWNLOAD_TOKEN_TTL_SECONDS: Final[int] = 600


def _workspace_e2a_inline_max_bytes() -> int:
    try:
        from agent_gateway.routing.agent_http_bridge import E2A_PAYLOAD_MAX_BYTES

        return int(E2A_PAYLOAD_MAX_BYTES)
    except Exception:  # noqa: BLE001
        return _WORKSPACE_E2A_INLINE_MAX_BYTES


def _workspace_download_response(
    service: Any,
    relative_path: Any,
    *,
    session_id: str,
    user_id: str,
) -> dict[str, Any]:
    """小文件 inline base64；超过 E2A 安全上限则签发 verified download token。"""
    blob = service.download_payload(relative_path)
    content = blob.get("content") or b""
    if not isinstance(content, (bytes, bytearray)):
        content = bytes(content)
    filename = str(blob.get("filename") or "download.bin")
    content_type = str(blob.get("content_type") or "application/octet-stream")
    size_bytes = len(content)
    inline_max = _workspace_e2a_inline_max_bytes()
    if size_bytes <= inline_max:
        return {
            "filename": filename,
            "content_type": content_type,
            "size_bytes": size_bytes,
            "content_b64": base64.b64encode(content).decode("ascii"),
        }

    from jiuwenswarm.common.file_download_token import build_verified_asset_download_info
    from jiuwenswarm.common.verified_download_assets import (
        get_verified_download_asset_owner,
    )

    owner = get_verified_download_asset_owner()
    expires_at = time.time() + _WORKSPACE_DOWNLOAD_TOKEN_TTL_SECONDS
    # 目录 zip / 已读入内存的内容：落临时文件再 stage；普通文件可 reference。
    source_path: Path | None = None
    try:
        rel = str(relative_path or "").strip()
        if rel:
            candidate = service.resolve(rel)
            if candidate.is_file() and candidate.stat().st_size == size_bytes:
                source_path = candidate
    except Exception:  # noqa: BLE001
        source_path = None

    if source_path is not None:
        asset = owner.stage(
            source_path,
            file_name=filename,
            expires_at=0,
            reference_only=True,
        )
    else:
        suffix = Path(filename).suffix[:32] or ".bin"
        fd, tmp_name = tempfile.mkstemp(prefix="ws-dl-", suffix=suffix)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
            asset = owner.stage(
                Path(tmp_name),
                file_name=filename,
                expires_at=expires_at,
            )
        finally:
            # G.FIO.04：mkstemp 产物必须 os.unlink（静态规则不认 Path.unlink）。
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    try:
        info = build_verified_asset_download_info(
            asset,
            filename,
            session_id=session_id,
            user_id=user_id,
        )
        owner.commit(asset)
    except Exception:
        owner.revoke(asset)
        raise
    return {
        "filename": filename,
        "content_type": content_type,
        "size_bytes": size_bytes,
        "download_token": info["download_token"],
        "download_url": info["download_url"],
    }


def _parse_optional_str(params: dict[str, Any], key: str) -> str | None:
    raw = params.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"{key} must be string")
    return raw.strip() or None


def _resolve_within_workspace(raw: str | None, base: Path) -> Path | None:
    """把 initial_dir 解析为注入 workspace 根内的绝对路径（决策 D3 边界）。

    - 空值 → 返回 workspace 根；
    - 绝对路径 → 展开 ``~`` 后必须位于 base 内（commonpath 校验），否则视为越界；
    - 相对路径 → 拼接在 base 下。
    """
    if not raw:
        return base
    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        try:
            candidate.resolve(strict=False)
        except OSError:
            pass
        base_resolved = base.resolve(strict=False)
        try:
            candidate_resolved = candidate.resolve(strict=False)
        except OSError:
            candidate_resolved = candidate
        if candidate_resolved != base_resolved and base_resolved not in candidate_resolved.parents:
            return None
        return candidate_resolved
    return (base / candidate).resolve(strict=False)


def _attachment_allowed_roots(session_id: str | None) -> list[Path]:
    """Return business-only roots whose files may back persisted attachments.

    The data root itself is deliberately excluded: it contains config/, logs/,
    credentials and other sessions' state. Only the agent workspace, the
    current session's uploads directory and registered project directories are
    allowed attachment sources.
    """
    roots: list[Path] = []
    try:
        roots.append(get_agent_workspace_dir().resolve(strict=False))
    except OSError:
        logger.debug("cannot resolve agent workspace for attachment guard", exc_info=True)
    if session_id:
        try:
            safe_session_id = safe_session_dirname(session_id)
            if safe_session_id:
                roots.append(
                    (get_agent_sessions_dir() / safe_session_id / "uploads").resolve(
                        strict=False
                    )
                )
        except Exception:  # noqa: BLE001
            logger.debug("cannot resolve session uploads for attachment guard", exc_info=True)
    roots.extend(_list_registered_project_dirs())
    return roots


def _list_registered_project_dirs() -> list[Path]:
    """Resolve explicitly registered project directories for attachment reads."""
    roots: list[Path] = []
    try:
        from jiuwenswarm.server.runtime.session import project_store

        for project in project_store.list_projects(include_hidden=True):
            project_dir = str(getattr(project, "project_dir", "") or "").strip()
            if not project_dir:
                continue
            try:
                roots.append(Path(project_dir).resolve(strict=False))
            except OSError:
                continue
    except Exception:  # noqa: BLE001
        logger.debug("project store unavailable for attachment guard", exc_info=True)
    return roots


# 外链导入（file.import_url）与文档附件共用同一大小上限；导入无分片，
# 超限即中止下载并删除半成品。
_IMPORT_URL_MAX_BYTES: Final = 100 * 1024 * 1024


class WorkspaceFileAdapter(GatewayAdapter):
    """工作区与文件域适配器：media/document/path/upload/file_import/im_file_persist。"""

    # file.upload_chunk 的首块认领登记：upload_id → 认领的绝对路径。上限防止
    # 异常客户端无限占内存（淘汰最旧登记，等同其上传作废，客户端需重来）。
    _UPLOAD_BINDINGS_MAX: Final = 256

    methods: frozenset[str] = frozenset(
        {
            ReqMethod.MEDIA_PERSIST.value,
            ReqMethod.MEDIA_DISCARD.value,
            ReqMethod.DOCUMENT_PERSIST.value,
            ReqMethod.DOCUMENT_FORMATS.value,
            ReqMethod.PATH_SELECT_DIRECTORY.value,
            ReqMethod.PATH_SELECT_FILES.value,
            ReqMethod.FILE_IMPORT_URL.value,
            ReqMethod.FILE_UPLOAD_CHUNK.value,
            ReqMethod.FILE_DOWNLOAD_VERIFIED_CHUNK.value,
            ReqMethod.FILE_READ_UPLOAD_CHUNK.value,
            ReqMethod.IM_FILE_PERSIST.value,
            ReqMethod.WORKSPACE_TREE.value,
            ReqMethod.WORKSPACE_PREVIEW.value,
            ReqMethod.WORKSPACE_USAGE.value,
            ReqMethod.WORKSPACE_ENTRIES_DELETE.value,
            ReqMethod.WORKSPACE_DOWNLOAD.value,
            ReqMethod.WORKSPACE_QUOTA_POLICY_REFRESH.value,
        }
    )

    def __init__(self) -> None:
        super().__init__()
        self._upload_bindings: OrderedDict[str, str] = OrderedDict()

    def _bind_upload(self, upload_id: str, target: str) -> None:
        """登记首块认领的落盘路径，供后续块做归属校验。"""
        self._upload_bindings.pop(upload_id, None)
        self._upload_bindings[upload_id] = target
        while len(self._upload_bindings) > self._UPLOAD_BINDINGS_MAX:
            self._upload_bindings.popitem(last=False)

    def _claimed_path(self, upload_id: str) -> str | None:
        """返回该 upload_id 首块认领的路径；未登记返回 None。"""
        bound = self._upload_bindings.get(upload_id)
        if bound is not None:
            self._upload_bindings.move_to_end(upload_id)
        return bound

    async def handle(self, request: AgentRequest) -> AgentResponse:
        method = request.req_method
        if method is not None and method.value.startswith("workspace."):
            return await self._handle_workspace(request)
        from jiuwenswarm.enterprise import is_enterprise

        if method in {ReqMethod.MEDIA_PERSIST, ReqMethod.DOCUMENT_PERSIST}:
            params = request.params if isinstance(request.params, dict) else {}
            enterprise = is_enterprise()
            tenant_root_resolved: Path | None = None
            allowed_roots: list[Path] | None = None
            if enterprise:
                from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

                tenant_root = TenantContext.current_tenant_root()
                if tenant_root is not None:
                    try:
                        tenant_root_resolved = tenant_root.resolve(strict=False)
                    except OSError:
                        tenant_root_resolved = None
            for field in ("media_items", "documents"):
                for item in params.get(field) or []:
                    if not isinstance(item, dict):
                        continue
                    for key in ("path", "original_path", "originalPath"):
                        raw_path = item.get(key)
                        if not raw_path:
                            continue
                        try:
                            candidate = Path(raw_path).expanduser()
                            resolved = candidate.resolve(strict=False)
                        except (OSError, ValueError, TypeError):
                            return build_error_response(
                                request,
                                "attachment path is invalid",
                                code="FORBIDDEN",
                            )
                        if not candidate.is_absolute():
                            return build_error_response(
                                request,
                                "attachment path must be absolute",
                                code="FORBIDDEN",
                            )
                        if enterprise:
                            outside = (
                                tenant_root_resolved is None
                                or not resolved.is_relative_to(tenant_root_resolved)
                            )
                        else:
                            if allowed_roots is None:
                                allowed_roots = _attachment_allowed_roots(request.session_id)
                            outside = not any(
                                resolved == root or root in resolved.parents
                                for root in allowed_roots
                            )
                        if outside:
                            return build_error_response(
                                request,
                                "attachment outside tenant workspace"
                                if enterprise
                                else "attachment outside workspace",
                                code="FORBIDDEN",
                            )
        if method in {
            ReqMethod.MEDIA_PERSIST,
            ReqMethod.DOCUMENT_PERSIST,
            ReqMethod.FILE_IMPORT_URL,
            ReqMethod.FILE_UPLOAD_CHUNK,
            ReqMethod.IM_FILE_PERSIST,
        }:
            await self._reload_quota_policies_if_enabled()
        if method == ReqMethod.MEDIA_PERSIST:
            return await self._handle_media_persist(request)
        if method == ReqMethod.MEDIA_DISCARD:
            return await self._handle_media_discard(request)
        if method == ReqMethod.DOCUMENT_PERSIST:
            return await self._handle_document_persist(request)
        if method == ReqMethod.DOCUMENT_FORMATS:
            return await self._handle_document_formats(request)
        if method == ReqMethod.PATH_SELECT_DIRECTORY:
            return await self._handle_select_directory(request)
        if method == ReqMethod.PATH_SELECT_FILES:
            return await self._handle_select_files(request)
        if method == ReqMethod.FILE_IMPORT_URL:
            return await self._handle_import_url(request)
        if method == ReqMethod.FILE_UPLOAD_CHUNK:
            return await self._handle_upload_chunk(request)
        if method == ReqMethod.FILE_DOWNLOAD_VERIFIED_CHUNK:
            return await self._handle_verified_download_chunk(request)
        if method == ReqMethod.FILE_READ_UPLOAD_CHUNK:
            return await self._handle_read_upload_chunk(request)
        if method == ReqMethod.IM_FILE_PERSIST:
            return await self._handle_im_file_persist(request)
        return build_error_response(
            request,
            f"unsupported method: {method}",
            code="BAD_REQUEST",
        )

    async def _reload_quota_policies_if_enabled(self) -> None:
        """上传/导入落盘前按 TTL 刷新策略缓存；通知失败时作为兜底。"""
        from jiuwenswarm.enterprise.capabilities.workspace.quota import (
            is_workspace_quota_enabled,
        )

        if not is_workspace_quota_enabled():
            return
        from jiuwenswarm.enterprise.capabilities.workspace.policy_reload import (
            reload_quota_policies_from_gateway_db,
        )

        await reload_quota_policies_from_gateway_db()

    async def _handle_quota_policy_refresh(self, request: AgentRequest) -> AgentResponse:
        """Gateway 策略变更后强制重载本进程 ``workspace_quota_policy`` 缓存。"""
        from jiuwenswarm.enterprise import is_enterprise

        if not is_enterprise():
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"refreshed": False, "policy_count": 0},
                metadata=request.metadata,
            )
        from jiuwenswarm.enterprise.capabilities.workspace.policy_reload import (
            reload_quota_policies_from_gateway_db,
        )

        try:
            rows = await reload_quota_policies_from_gateway_db(
                force=True,
                raise_on_error=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "[workspace.quota] policy cache refresh failed: %s",
                exc,
            )
            return build_error_response(
                request,
                "workspace quota policy cache refresh failed",
                code="WORKSPACE_QUOTA_POLICY_RELOAD_FAILED",
            )
        logger.info(
            "[workspace.quota] policy cache refreshed count=%s",
            len(rows),
        )
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"refreshed": True, "policy_count": len(rows)},
            metadata=request.metadata,
        )

    async def _handle_workspace(self, request: AgentRequest) -> AgentResponse:
        if request.req_method == ReqMethod.WORKSPACE_QUOTA_POLICY_REFRESH:
            # 策略刷新是异步读库，不能放进下面的 to_thread(execute)；
            # 未识别的 workspace.* 会落到 usage，所以必须先拦住。
            return await self._handle_quota_policy_refresh(request)
        from jiuwenswarm.enterprise.capabilities.workspace.service import (
            WorkspaceError,
            WorkspaceService,
        )
        from jiuwenswarm.enterprise.capabilities.workspace.quota import (
            get_cached_used,
            mark_usage_active,
            measure_and_cache,
        )
        from jiuwenswarm.common.utils import get_multi_tenant_user_workspace_dir
        from jiuwenswarm.enterprise.tenant.tenant_agent_pool import TenantAgentPool

        params = request.params if isinstance(request.params, dict) else {}
        service = WorkspaceService(get_multi_tenant_user_workspace_dir())

        def _force_refresh(raw_params: dict[str, Any]) -> bool:
            # HTTP query ``force_refresh=1`` 经 Gateway _coerce_query_value 会变成 int 1。
            raw = raw_params.get("force_refresh")
            if raw is True or raw == 1:
                return True
            if isinstance(raw, str) and raw.strip().lower() in {"1", "true", "yes", "on"}:
                return True
            return False

        def _resolve_used_bytes() -> int:
            group_id, bot_id, user_id = TenantAgentPool.extract_triple(request)
            root = service.tenant_root
            if _force_refresh(params):
                return measure_and_cache(
                    root, user_id=user_id, group_id=group_id, bot_id=bot_id
                )
            mark_usage_active(root, user_id=user_id, group_id=group_id, bot_id=bot_id)
            return get_cached_used(root)

        def execute():
            if request.req_method == ReqMethod.WORKSPACE_TREE:
                return service.list_tree(
                    params.get("relative_path"),
                    deletable_only=params.get("deletable_only"),
                    offset=params.get("offset"),
                    limit=params.get("limit"),
                )
            if request.req_method == ReqMethod.WORKSPACE_PREVIEW:
                # 与 Gateway parse_preview_max_bytes 对齐：缺省 512KiB / 硬顶 1MiB；
                # 非法值抛 ValueError → 上层映射为 BAD_REQUEST。
                raw_max = params.get("max_bytes")
                if raw_max is None or raw_max == "":
                    limit = 512 * 1024
                else:
                    if isinstance(raw_max, bool):
                        raise ValueError("max_bytes must be a positive integer")
                    try:
                        limit = int(raw_max)
                    except (TypeError, ValueError) as exc:
                        raise ValueError("max_bytes must be a positive integer") from exc
                    if limit <= 0:
                        raise ValueError("max_bytes must be a positive integer")
                limit = min(limit, 1024 * 1024)
                return service.preview_file(params.get("relative_path"), max_bytes=limit)
            if request.req_method == ReqMethod.WORKSPACE_ENTRIES_DELETE:
                paths = params.get("relative_paths")
                if not isinstance(paths, list):
                    raise ValueError("relative_paths must be a list")
                data = service.delete_entries(paths)
                # 删除会改磁盘占用：必须重新 du 并回写缓存，否则 Gateway
                # upsert_usage_cache 会一直沿用删前用量（对齐 !7494 语义）。
                group_id, bot_id, user_id = TenantAgentPool.extract_triple(request)
                used = measure_and_cache(
                    service.tenant_root,
                    user_id=user_id,
                    group_id=group_id,
                    bot_id=bot_id,
                )
                data = {**data, "used_bytes": used}
                return data
            if request.req_method == ReqMethod.WORKSPACE_DOWNLOAD:
                _gid, _bid, uid = TenantAgentPool.extract_triple(request)
                return _workspace_download_response(
                    service,
                    params.get("relative_path"),
                    session_id=str(request.session_id or ""),
                    user_id=str(uid or ""),
                )
            # usage：按设计只回 used_bytes；limit/status 由 Gateway 现算。
            return {"used_bytes": _resolve_used_bytes()}

        try:
            payload = await asyncio.to_thread(execute)
        except WorkspaceError as exc:
            return build_error_response(request, exc.message, code=exc.code)
        except (ValueError, TypeError):
            return build_error_response(request, "invalid workspace request", code="BAD_REQUEST")
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id,
            ok=True, payload=payload, metadata=request.metadata,
        )

    async def _handle_media_persist(self, request: AgentRequest) -> AgentResponse:
        params = request.params if isinstance(request.params, dict) else {}
        normalized = dict(params)
        try:
            # 落盘为小 IO（base64 图片 ≤10MB×≤8 张），但放线程池避免阻塞事件循环
            await asyncio.to_thread(
                normalize_chat_media_attachments,
                normalized,
                request.session_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[WorkspaceFileAdapter] media.persist failed: %s", exc)
            return build_error_response(request, str(exc), code="INTERNAL_ERROR")
        # 与 Web 原 handler 一致：只回传关心的 key
        payload: dict[str, Any] = {}
        for key in ("content", "query", "media_items", "files"):
            if key in normalized:
                payload[key] = normalized[key]
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    async def _handle_media_discard(self, request: AgentRequest) -> AgentResponse:
        params = request.params if isinstance(request.params, dict) else {}
        raw_path = params.get("path")
        if not isinstance(raw_path, str):
            return build_error_response(request, "path is required", code="BAD_REQUEST")
        try:
            payload = await asyncio.to_thread(
                discard_session_upload,
                request.session_id,
                raw_path,
            )
        except ValueError as exc:
            return build_error_response(request, str(exc), code="BAD_REQUEST")
        except OSError as exc:
            logger.exception("[WorkspaceFileAdapter] media.discard failed: %s", exc)
            return build_error_response(request, str(exc), code="INTERNAL_ERROR")
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    async def _handle_document_persist(self, request: AgentRequest) -> AgentResponse:
        params = request.params if isinstance(request.params, dict) else {}
        normalized = dict(params)
        try:
            # 文档校验含逐条 path.is_file/stat 同步 IO，放线程池避免阻塞事件循环。
            # 浏览器 base64 文档落盘同样放在线程池（与 media.persist 一致）。
            await asyncio.to_thread(
                persist_and_parse_documents,
                normalized,
                request.session_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[WorkspaceFileAdapter] document.persist failed: %s", exc)
            return build_error_response(request, str(exc), code="INTERNAL_ERROR")
        payload: dict[str, Any] = {}
        for key in (
            "content",
            "query",
            "media_items",
            "files",
            "documents",
            "document_errors",
            "forbidden_formats",
        ):
            if key in normalized:
                payload[key] = normalized[key]
        if "forbidden_formats" not in payload:
            payload["forbidden_formats"] = forbidden_formats()
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    async def _handle_document_formats(self, request: AgentRequest) -> AgentResponse:
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"forbidden_formats": forbidden_formats()},
            metadata=request.metadata,
        )

    async def _handle_select_directory(self, request: AgentRequest) -> AgentResponse:
        params = request.params if isinstance(request.params, dict) else {}
        try:
            initial_dir = _parse_optional_str(params, "initial_dir")
        except ValueError as exc:
            return build_error_response(request, str(exc), code="BAD_REQUEST")

        base = get_agent_workspace_dir()
        if not initial_dir:
            # 无明确目标时不再把 workspace 根当作"已选中"返回（否则前端会直接
            # 用目录名创建项目、默认选中 jiuwen workspace，且跳过命名步骤）。
            # AgentOS/远程部署的容器内无法弹系统目录选择器，返回 UNSUPPORTED
            # 让前端回退到手动输入表单（项目名 + 绝对路径，见
            # frontend selectProjectDirectory 的 unsupported 分支）。
            return build_error_response(
                request,
                "system directory picker is unavailable in this environment; "
                "enter the project name and absolute path manually",
                code="UNSUPPORTED",
            )
        selected = _resolve_within_workspace(initial_dir, base)
        if selected is None:
            return build_error_response(
                request,
                "initial_dir must be inside the agent workspace",
                code="BAD_REQUEST",
            )
        if not selected.exists():
            # 注入目录尚未创建：返回 cancelled，前端回落（与对话框取消同形）
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"path": None, "cancelled": True},
                metadata=request.metadata,
            )
        if not selected.is_dir():
            return build_error_response(
                request, "path is not a directory", code="BAD_REQUEST"
            )
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"path": str(selected), "cancelled": False},
            metadata=request.metadata,
        )

    async def _handle_select_files(self, request: AgentRequest) -> AgentResponse:
        params = request.params if isinstance(request.params, dict) else {}
        try:
            initial_dir = _parse_optional_str(params, "initial_dir")
        except ValueError as exc:
            return build_error_response(request, str(exc), code="BAD_REQUEST")
        raw_multiple = params.get("allow_multiple", True)
        if not isinstance(raw_multiple, bool):
            return build_error_response(
                request, "allow_multiple must be boolean", code="BAD_REQUEST"
            )
        # allow_multiple 仅影响前端交互，枚举行为一致；保留参数校验契约

        base = get_agent_workspace_dir()
        selected_dir = _resolve_within_workspace(initial_dir, base)
        if selected_dir is None:
            return build_error_response(
                request,
                "initial_dir must be inside the agent workspace",
                code="BAD_REQUEST",
            )

        def _enumerate_files() -> list[dict[str, Any]]:
            if not selected_dir.is_dir():
                return []
            files: list[dict[str, Any]] = []
            try:
                entries = sorted(selected_dir.iterdir(), key=lambda p: p.name.lower())
            except OSError as exc:
                logger.warning("[WorkspaceFileAdapter] path.select_files list failed: %s", exc)
                return []
            for entry in entries:
                if not entry.is_file():
                    continue
                if entry.name.startswith(_HIDDEN_PREFIXES):
                    continue
                files.append(_describe_local_file(entry))
                if len(files) >= _SELECT_FILES_LIMIT:
                    break
            return files

        try:
            files = await asyncio.to_thread(_enumerate_files)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[WorkspaceFileAdapter] path.select_files failed: %s", exc)
            return build_error_response(request, str(exc), code="INTERNAL_ERROR")
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"files": files, "cancelled": False},
            metadata=request.metadata,
        )

    async def _handle_im_file_persist(self, request: AgentRequest) -> AgentResponse:
        """IM 平台附件落盘（在 AgentServer 注入目录写入 <平台>_files/downloads）。

        Gateway 通过平台 API 下载附件字节后，经 base64 交给本 method 落盘到
        注入目录，返回带本地 ``path`` 的文件元数据供后续链路消费；Gateway
        不再直写 ``agent/workspace/<平台>_files/downloads/``（方案 §10.5 / 决策 D6）。
        """
        import base64 as _base64
        import re as _re

        params = request.params if isinstance(request.params, dict) else {}
        platform = str(params.get("platform") or "").strip().lower()
        if not platform or not _re.fullmatch(r"[a-z0-9_-]+", platform):
            return build_error_response(request, "platform is required", code="BAD_REQUEST")
        category = str(params.get("category") or "").strip().lower()
        if not category or not _re.fullmatch(r"[a-z0-9_-]+", category):
            return build_error_response(request, "category is required", code="BAD_REQUEST")
        filename = str(params.get("filename") or "").strip()
        if not filename:
            return build_error_response(request, "filename is required", code="BAD_REQUEST")
        raw_data = params.get("data")
        if not isinstance(raw_data, str) or not raw_data:
            return build_error_response(request, "data (base64) is required", code="BAD_REQUEST")

        try:
            content = _base64.b64decode(raw_data, validate=True)
        except Exception as exc:  # noqa: BLE001
            return build_error_response(request, f"invalid base64 data: {exc}", code="BAD_REQUEST")
        if not content:
            return build_error_response(request, "data (base64) is empty", code="BAD_REQUEST")

        workspace = get_agent_workspace_dir()
        base_dir = workspace / f"{platform}_files" / "downloads" / category
        try:
            # 独占创建（O_EXCL）完成同名去重：check-then-write 在并发同名请求
            # 下会相互覆盖（atomic_write_unique 关闭该竞态窗口）。
            target = atomic_write_unique(base_dir / filename, content)
        except OSError as exc:
            logger.exception("[WorkspaceFileAdapter] im.file_persist write failed: %s", exc)
            return build_error_response(request, f"failed to persist attachment: {exc}", code="INTERNAL_ERROR")

        mime_type, _ = mimetypes.guess_type(filename)
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={
                "path": str(target),
                "name": target.name,
                "filename": filename,
                "size": len(content),
                "mime_type": mime_type or "application/octet-stream",
                "platform": platform,
                "file_category": category,
            },
            metadata=request.metadata,
        )

    async def _handle_upload_chunk(self, request: AgentRequest) -> AgentResponse:
        """Append one Gateway-uploaded chunk to the current user directory.

        AgentOS routes every chunk through its existing E2A connection, so the
        destination is selected by the authenticated Gateway route rather than
        by a Gateway-local HTTP address.  ``user_id`` is intentionally not
        inspected here: this process's injected data directory is authoritative.
        """
        params = request.params if isinstance(request.params, dict) else {}
        upload_id = str(params.get("upload_id") or "").strip()
        rel_path = str(params.get("target_rel_path") or "").strip().replace("\\", "/")
        resolved_path = str(params.get("resolved_path") or "").strip()
        raw_chunk = params.get("data")
        is_final = bool(params.get("final", False))
        if not upload_id or not rel_path or not isinstance(raw_chunk, str):
            return build_error_response(request, "upload_id, target_rel_path and data are required", code="BAD_REQUEST")
        if rel_path.startswith("/") or ".." in rel_path.split("/"):
            return build_error_response(request, "invalid_target_path", code="BAD_REQUEST")
        try:
            chunk = base64.b64decode(raw_chunk, validate=True)
        except Exception as exc:  # noqa: BLE001
            return build_error_response(request, f"invalid base64 data: {exc}", code="BAD_REQUEST")
        if not chunk:
            return build_error_response(request, "data is empty", code="BAD_REQUEST")

        target = (
            Path(resolved_path).resolve(strict=False)
            if resolved_path
            else (get_user_workspace_dir() / rel_path).resolve(strict=False)
        )
        if not is_path_within_user_dirs(str(target)):
            return build_error_response(request, "path_outside_workspace", code="BAD_REQUEST")
        if resolved_path:
            # 后续块只允许追加到本 upload_id 首块认领的文件：resolved_path 若
            # 不校验归属，客户端可对工作区内任意既有文件（team.db、会话产物、
            # 其他上传）追加写入造成静默损坏。
            claimed = self._claimed_path(upload_id)
            if claimed is None:
                return build_error_response(request, "unknown_upload_id", code="UNKNOWN_UPLOAD_ID")
            if str(target) != claimed:
                return build_error_response(request, "upload_target_mismatch", code="UPLOAD_TARGET_MISMATCH")
        try:
            if not resolved_path:
                # 首块用独占创建（O_EXCL）认领同名去重槽位：并发首块
                # check-then-write 会写进同一路径互相覆盖。后续块 append 到
                # 本上传已认领的 resolved_path，无同名竞态。
                target = await asyncio.to_thread(atomic_write_unique, target, chunk)
                self._bind_upload(upload_id, str(target.resolve(strict=False)))
            else:
                await asyncio.to_thread(_append_upload_chunk, target, chunk)
            size = target.stat().st_size
        except OSError as exc:
            logger.warning("[WorkspaceFileAdapter] file.upload_chunk write failed: %s", exc)
            return build_error_response(request, f"failed to persist upload: {exc}", code="INTERNAL_ERROR")
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"path": str(target), "size": size, "upload_id": upload_id, "final": is_final},
            metadata=request.metadata,
        )

    async def _handle_read_upload_chunk(self, request: AgentRequest) -> AgentResponse:
        from jiuwenswarm.server.runtime.attachments.upload_storage import (
            UPLOAD_READ_CHUNK_BYTES, read_session_upload_chunk,
        )

        params = request.params or {}
        try:
            payload = await asyncio.to_thread(
                read_session_upload_chunk, request.session_id or "", str(params.get("path") or ""),
                int(params.get("offset", 0)), int(params.get("limit", UPLOAD_READ_CHUNK_BYTES)),
            )
        except PermissionError:
            return build_error_response(request, "upload access denied", code="FORBIDDEN")
        except FileNotFoundError:
            return build_error_response(request, "upload not found", code="NOT_FOUND")
        except (ValueError, TypeError):
            return build_error_response(request, "invalid upload request", code="BAD_REQUEST")
        except OSError:
            return build_error_response(request, "upload is unavailable", code="FORBIDDEN")
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id,
            ok=True, payload=payload, metadata=request.metadata,
        )

    async def _handle_verified_download_chunk(
        self,
        request: AgentRequest,
    ) -> AgentResponse:
        """Validate and read one bounded authorized-file chunk."""
        params = request.params if isinstance(request.params, dict) else {}
        token = str(params.get("token") or "").strip()
        try:
            offset = int(params.get("offset", 0))
            limit = int(params.get("limit", _VERIFIED_DOWNLOAD_CHUNK_MAX_BYTES))
        except (TypeError, ValueError):
            return build_error_response(
                request,
                "offset and limit must be integers",
                code="BAD_REQUEST",
            )
        if not token or offset < 0 or not 0 < limit <= _VERIFIED_DOWNLOAD_CHUNK_MAX_BYTES:
            return build_error_response(
                request,
                "invalid token, offset, or limit",
                code="BAD_REQUEST",
            )

        from jiuwenswarm.agents.harness.common.tools.web_file_download import (
            validate_file_download_token,
        )

        payload = validate_file_download_token(
            token,
            session_id=request.session_id,
        )
        if payload is None or payload.get("kind") != "verified_asset_v1":
            return build_error_response(
                request,
                "verified download token rejected",
                code="FORBIDDEN",
            )

        from jiuwenswarm.enterprise import is_enterprise
        from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

        tenant_key = TenantContext.current_tenant_key()
        if is_enterprise() and (not tenant_key or payload.get("tenant_key") != tenant_key):
            return build_error_response(request, "download context mismatch", code="FORBIDDEN")

        try:
            claimed_size = int(payload.get("size"))
        except (TypeError, ValueError):
            return build_error_response(
                request,
                "verified asset claims are invalid",
                code="FORBIDDEN",
            )
        reference_only = payload.get("exp") == 0
        if claimed_size < 0 or (not reference_only and offset > claimed_size):
            return build_error_response(
                request,
                "verified asset range is invalid",
                code="BAD_REQUEST",
            )

        file_path = Path(str(payload.get("path") or ""))
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        file_descriptor: int | None = None
        try:
            file_descriptor = os.open(file_path, flags, 0o400)
            file_stat = os.fstat(file_descriptor)
            if reference_only:
                claimed_size = file_stat.st_size
            if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_size != claimed_size:
                return build_error_response(
                    request,
                    "verified asset changed after authorization",
                    code="FORBIDDEN",
                )
            if offset > claimed_size:
                return build_error_response(
                    request,
                    "verified asset range is invalid",
                    code="BAD_REQUEST",
                )
            os.lseek(file_descriptor, offset, os.SEEK_SET)
            data = os.read(file_descriptor, min(limit, claimed_size - offset))
        except OSError:
            return build_error_response(
                request,
                "verified asset is unavailable",
                code="NOT_FOUND",
            )
        finally:
            if file_descriptor is not None:
                os.close(file_descriptor)

        name = Path(str(payload.get("name") or "download")).name or "download"
        from jiuwenswarm.common.file_download_token import guess_download_mime_type

        mime_type = guess_download_mime_type(name)
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={
                "data_base64": base64.b64encode(data).decode("ascii"),
                "offset": offset,
                "chunk_size": len(data),
                "size": claimed_size,
                "eof": offset + len(data) >= claimed_size,
                "name": name,
                "mime_type": mime_type,
            },
            metadata=request.metadata,
        )

    async def _handle_import_url(self, request: AgentRequest) -> AgentResponse:
        """chat.send 上行外部 url 文件导入（AgentServer 下载落盘注入目录）。

        Gateway ``web_connect._process_files`` 不再下载/落盘，改为把 ``files``
        中的外部 ``url`` 列表经本 method 交给 AgentServer：AgentServer 在
        ``get_agent_workspace_dir()``（注入目录）下载落盘，返回带本地 ``path``
        的文件元数据，供后续 CHAT_SEND 链路消费。Gateway 全程不接触文件内容。
        """
        params = request.params if isinstance(request.params, dict) else {}
        raw_files = params.get("files")
        overwrite = bool(params.get("overwrite", False))
        from jiuwenswarm.enterprise import is_enterprise

        if is_enterprise():
            from jiuwenswarm.server.runtime.attachments.obs_attachments import import_obs_files
            from jiuwenswarm.enterprise.capabilities.workspace.quota import WorkspaceQuotaExceeded

            try:
                imported = await asyncio.to_thread(import_obs_files, request)
            except WorkspaceQuotaExceeded:
                return build_error_response(request, "WORKSPACE_QUOTA_EXCEEDED", code="WORKSPACE_QUOTA_EXCEEDED")
            except (ValueError, OSError):
                return build_error_response(request, "invalid attachment import", code="BAD_REQUEST")
            except Exception:
                return build_error_response(request, "object store unavailable", code="SERVICE_UNAVAILABLE")
            return AgentResponse(
                request_id=request.request_id, channel_id=request.channel_id,
                ok=True, payload={"files": imported}, metadata=request.metadata,
            )
        if not isinstance(raw_files, list):
            return build_error_response(
                request, "files must be a list", code="BAD_REQUEST"
            )
        imported: list[dict[str, Any]] = []
        for item in raw_files:
            if not isinstance(item, dict):
                imported.append(item)
                continue
            try:
                if overwrite:
                    result = await asyncio.to_thread(
                        _import_url_file, item, overwrite=True
                    )
                else:
                    # Keep the historical one-argument call for the default
                    # AgentOS behavior and existing extension hooks.
                    result = await asyncio.to_thread(_import_url_file, item)
                imported.append(result)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[WorkspaceFileAdapter] file.import_url item failed: %s", exc)
                imported.append({**item, "error": str(exc)})
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"files": imported},
            metadata=request.metadata,
        )


def _append_upload_chunk(target: Path, chunk: bytes) -> None:
    """Append a decoded E2A upload chunk without buffering the complete file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("ab") as handle:
        handle.write(chunk)


def _import_url_file(item: dict[str, Any], *, overwrite: bool = False) -> dict[str, Any]:
    """下载单个外部 url 文件到注入 workspace 并返回带本地 path 的元数据。"""
    import mimetypes as _mimetypes
    from urllib.parse import urlsplit
    import urllib.request

    file_url = str(item.get("url") or item.get("uri") or "").strip()
    if not file_url:
        raise ValueError("missing url for file import")
    if urlsplit(file_url).scheme.lower() not in {"http", "https"}:
        # urllib 默认 FileHandler 会原样读取 file:// 等本地地址，等于把
        # 服务器任意文件导进用户工作区；外部导入只允许 http(s)。
        raise ValueError("only http(s) urls can be imported")
    fallback_name = "download"
    try:
        fallback_name = Path(file_url.split("?")[0]).name or "download"
    except (ValueError, IndexError):
        pass
    filename = str(
        item.get("name") or item.get("filename") or fallback_name
    ).strip() or "download"
    # 落盘名只保留文件名本身：overwrite 直写与 unique 变体都以 workspace
    # 根为基准，携带分隔符/".." 的名字会逃逸出注入目录。
    filename = Path(filename.replace("\\", "/")).name
    if filename in {"", ".", ".."}:
        filename = "download"

    workspace_dir = get_agent_workspace_dir()
    workspace_dir.mkdir(parents=True, exist_ok=True)
    target = workspace_dir / filename if overwrite else unique_upload_path(workspace_dir / filename)

    req = urllib.request.Request(file_url, headers={"User-Agent": "jiuwenswarm-agent"})
    opened = False
    try:
        with urllib.request.urlopen(req, timeout=60) as upstream:  # noqa: S310
            with open(target, "wb") as out:
                # 只有真正打开过落盘文件才需要清理：urlopen 在 open() 之前失败
                # 时（DNS/超时/4xx/5xx），overwrite 目标的旧内容完好，删除会
                # 无谓销毁用户既有文件。
                opened = True
                written = 0
                while True:
                    chunk = upstream.read(65536)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > _IMPORT_URL_MAX_BYTES:
                        raise ValueError("imported file exceeds the 100 MiB import limit")
                    out.write(chunk)
    except BaseException:
        if opened:
            # 失败不落半成品：非 overwrite 目标是新认领的唯一路径，删除无副
            # 作用；overwrite 目标的旧内容在打开瞬间已被截断，保留残片只会
            # 更误导。
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    size = 0
    try:
        size = target.stat().st_size
    except OSError:
        pass
    mime_type, _ = _mimetypes.guess_type(target.name)
    return {
        **item,
        "path": str(target),
        "filename": target.name,
        "size": size,
        "mime_type": mime_type or "application/octet-stream",
    }


def _describe_local_file(path: Path) -> dict[str, Any]:
    """与桌面端 select_local_files 同形的文件元数据。

    - image 文件附带 ``base64`` 内容（≤4MB，``_SELECT_IMAGE_MAX_BYTES``），
      供前端 ``InputArea`` 预览与上传（前端硬判 ``kind=image && base64``）；
    - document 只返回路径元数据（内容经 CHAT_SEND 链路按 ``@path`` 引用）。
    """
    filename = path.name
    mime_type, _ = mimetypes.guess_type(filename)
    if not mime_type:
        mime_type = "application/octet-stream"
    suffix = path.suffix.lower()
    kind = "image" if suffix in _IMAGE_EXTENSIONS else "document"
    size = 0
    try:
        size = path.stat().st_size
    except OSError:
        pass
    info: dict[str, Any] = {
        "path": str(path),
        "filename": filename,
        "size": size,
        "mime_type": mime_type,
        "kind": kind,
    }
    if kind == "image" and 0 < size <= _SELECT_IMAGE_MAX_BYTES:
        try:
            info["base64"] = base64.b64encode(path.read_bytes()).decode("ascii")
        except OSError as exc:
            logger.warning(
                "[WorkspaceFileAdapter] select_files 读取图片失败: %s error=%s",
                path,
                exc,
            )
    return info
