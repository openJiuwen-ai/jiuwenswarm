# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""assets.export / assets.import 业务入口（kind 无关编排层）。

- 导出：适配器定位物料 → 单根打包到受控导出目录 → 按版签发短效
  下载信息（个人版路径 token + ``PURPOSE_ASSET_EXPORT``；企业版
  verified download / E2A，避开 AgentOS ``/home/agentos`` 路径根）→
  返回 ``{download_url, filename, size_bytes, sha256}``；
- 导入：path 必须来自 ``/file-api/assets/upload-temp`` 的受控暂存 →
  安全解包 → 缺省 kind 时按适配器注册顺序嗅探 → 分发导入 → 返回
  ``{kind, id, pending_connectors?}``；
- 桌面暂存：``assets.stage_local`` 把桌面壳给出的本机绝对路径复制进
  与 upload-temp 相同的受控暂存根（同防护），返回 ``{path}``，前端
  两通道统一走 ``assets.import``；仅 WS 入口，有意不注册 HTTP 北向
  （见 ``stage_local_asset`` docstring）。

本层向上抛出的异常由入口 handler 收敛：``AssetError`` 透传、带 ``.code``
的内部异常（SafeArchiveError 等）查表映射、无内部码的 ``ValueError``
视为参数非法、其余 INTERNAL_ERROR 兜底（见 errors 模块约定）。
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from jiuwenswarm.common.file_download_token import (
    PURPOSE_ASSET_EXPORT,
    build_file_download_info,
    build_verified_asset_download_info,
)
from jiuwenswarm.common.safe_archive import (
    ArchiveLimits,
    extract_archive_safely,
    pack_directory_single_root,
)
from jiuwenswarm.common.verified_download_assets import get_verified_download_asset_owner
from jiuwenswarm.server.runtime.assets.contract import (
    AssetKind,
    build_export_filename,
    is_windows_reserved_stem,
    normalize_asset_kind,
    parse_export_params,
    parse_import_params,
    parse_stage_local_params,
    parse_stage_url_params,
    sanitize_export_stem,
    validate_asset_id,
)
from jiuwenswarm.server.runtime.assets.errors import AssetError, AssetErrorCode
from jiuwenswarm.server.runtime.assets.registry import (
    get_asset_adapter,
    registered_asset_kinds,
)
from jiuwenswarm.server.runtime.assets.staging import (
    assets_export_root,
    assets_upload_root,
    discard_staged_package,
    prune_stale_entries,
    store_staged_package,
)

logger = logging.getLogger(__name__)


def _install_default_adapters() -> None:
    """装配默认真实适配器（skill 等）。

    延迟且幂等：HTTP（handlers/assets）与 WS（agent_adapter）两个入口
    共用本模块，首次调用前完成注册；未注册的 kind 收敛为契约错误。
    """
    from jiuwenswarm.server.runtime.assets.adapters import install_default_adapters

    install_default_adapters()


_install_default_adapters()

# 导出下载 token 有效期（秒）：导出后应立即完成下载，短时效缩小
# token 泄露后的可用窗口。
EXPORT_DOWNLOAD_EXPIRES_S = 600

# 下载文件名显示名主干的上限（UTF-8 字节）。文件名单段受文件系统
# NAME_MAX（常见 255 字节）约束，而显示名是用户自由输入、可能很长；
# 不截断会让 zip 落盘时才抛 OSError（非 AssetError，被兜底成
# INTERNAL_ERROR）。取 120 字节为版本后缀与 ".zip" 留足余量。只截显示
# 名，回退的 asset_id 不截（其长度由包命名约束，且 skill 导出走该回退，
# 行为须逐字节不变）。
_MAX_EXPORT_STEM_BYTES = 120


def _truncate_export_stem(stem: str, budget: int = _MAX_EXPORT_STEM_BYTES) -> str:
    """把已清洗的文件名主干按字节预算截断，不切断多字节字符。"""
    encoded = stem.encode("utf-8")
    if len(encoded) <= budget:
        return stem
    return encoded[:budget].decode("utf-8", "ignore")


def _build_verified_export_download_info(
    zip_path: Path,
    filename: str,
    *,
    session_id: str = "",
    user_id: str = "",
    expires_in: int = EXPORT_DOWNLOAD_EXPIRES_S,
) -> dict[str, Any]:
    """把导出 zip 登记为 verified download 资产并签发短效下载信息。

    与 ``send_file_to_user`` / 工作区大文件下载同构：token ``kind=verified_asset_v1``，
    Gateway 走 E2A ``file.download_verified_chunk``，避免企业版 AgentOS 容器
    文件 API 只认 ``/home/agentos`` 路径根导致的 400。
    """
    owner = get_verified_download_asset_owner()
    expires_at = time.time() + max(int(expires_in), 1)
    # 不可 reference_only：reference 强制 expires_at=0（不过期），与导出短时效冲突；
    # 复制进 download-assets 根后由 sweeper 按 expires_at 回收。
    asset = owner.stage(zip_path, file_name=filename, expires_at=expires_at)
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
    return info


def _build_export_download_info(
    zip_path: Path,
    filename: str,
    *,
    session_id: str = "",
    user_id: str = "",
    expires_in: int = EXPORT_DOWNLOAD_EXPIRES_S,
) -> dict[str, Any]:
    """按版签发导出下载信息。

    - 个人版：路径 token + ``PURPOSE_ASSET_EXPORT``（Gateway/AgentServer 共盘，
      本机 ``/file-api/download`` 直接读 ``asset_exports``）。
    - 企业版：verified download（E2A 分块），避开 AgentOS 路径根限制。
    """
    from jiuwenswarm.enterprise import is_enterprise

    if is_enterprise():
        return _build_verified_export_download_info(
            zip_path,
            filename,
            session_id=session_id,
            user_id=user_id,
            expires_in=expires_in,
        )
    return build_file_download_info(
        str(zip_path),
        filename,
        session_id=session_id,
        expires_in=expires_in,
        user_id=user_id,
        purpose=PURPOSE_ASSET_EXPORT,
    )


def export_asset(
    params: Any,
    *,
    session_id: str = "",
    user_id: str = "",
) -> dict[str, Any]:
    """执行 assets.export，返回 ``{download_url, filename, size_bytes, sha256}``。"""
    parsed = parse_export_params(params)
    kind: AssetKind = parsed["kind"]
    version = parsed.get("version")
    adapter = get_asset_adapter(kind)
    if adapter is None:
        # kind 合法但本部署未实现导出（如预留的 plugin）：按受限资产不可导出。
        raise AssetError(
            AssetErrorCode.EXPORT_FORBIDDEN,
            f"资产类型 {kind.value} 暂不支持导出",
            details={"kind": kind.value},
        )
    source = adapter.locate_export(parsed["local_id"], version)
    asset_id = validate_asset_id(source.asset_id)

    export_root = assets_export_root()
    prune_stale_entries(export_root)
    # 下载文件名主干优先取 UI 显示名（与界面列表一致），缺省回退 asset_id；
    # 显示名先经 sanitize 清洗、再按字节预算截断，产物不含路径分隔符与文件名
    # 特殊字符、不超文件名单段长度上限，必然通过 build_export_filename 内部的
    # 安全校验。显示名命中 Windows 保留设备名（NUL、CON.txt 等）时视同不可
    # 用：否则 Windows 部署到落盘才抛 OSError（非 AssetError，兜底成
    # INTERNAL_ERROR）；asset_id 是既有包目录名，在当前文件系统必然可写。
    # 包内顶层目录仍为 asset_id（root_name 单独传入），不受下载文件名影响。
    display_stem = _truncate_export_stem(sanitize_export_stem(source.display_name))
    filename_stem = (
        asset_id
        if not display_stem or is_windows_reserved_stem(display_stem)
        else display_stem
    )
    filename = build_export_filename(filename_stem, source.version or version)
    # 每次导出落独立子目录：并发导出同一资产不互相覆盖；子目录名随机，
    # 包文件 basename 保持契约文件名（下载端按 basename 生成
    # Content-Disposition）。
    export_dir = export_root / uuid.uuid4().hex[:12]
    export_dir.mkdir(parents=True)
    zip_path = export_dir / filename
    try:
        packed = pack_directory_single_root(
            source.source_dir,
            zip_path,
            root_name=asset_id,
            exclude_paths=source.exclude_paths,
            extra_files=source.extra_files,
        )
        info = _build_export_download_info(
            zip_path,
            filename,
            session_id=session_id,
            user_id=user_id,
            expires_in=EXPORT_DOWNLOAD_EXPIRES_S,
        )
    except BaseException:
        shutil.rmtree(export_dir, ignore_errors=True)
        raise
    return {
        "download_url": info["download_url"],
        "filename": filename,
        "size_bytes": packed.artifact.size_bytes,
        "sha256": packed.artifact.sha256,
    }


_ENTERPRISE_IMPORT_KINDS = frozenset({AssetKind.AGENT_TEMPLATE, AssetKind.AGENT_GROUP})

# v0.2.11 发布说明公示的专家/专家团导出方法名：与统一资产导出 assets.export
# 等价。保留为薄别名，避免按发行说明调用的客户端收到不支持的方法。
EXPORT_ALIAS_KINDS: dict[str, str] = {
    "agent_templates.export_local": "agent_template",
    "agent_groups.export_local": "agent_group",
}


def _normalize_export_alias_params(kind: str, params: Any) -> dict[str, Any]:
    """把 ``*.export_local`` 入参归一为 ``assets.export`` 契约。

    别名已锁定 kind，入参里的 ``kind`` 若与别名不一致则拒绝；``id`` 是包管理
    目录 RPC 的惯用键，兼容为统一契约的 ``local_id``。

    ``kind: null``（显式传 null）等同未传：客户端把可选字段无脑序列化时会带
    出 null，按缺省处理不拒绝；只有显式传了**不同**的 kind 才报 mismatch。
    """
    if not isinstance(params, dict):
        raise ValueError(f"kind={kind} export params must be an object")
    normalized = dict(params)
    if "local_id" not in normalized and "id" in normalized:
        normalized["local_id"] = normalized.pop("id")
    declared_kind = normalized.pop("kind", None)
    if declared_kind is not None and normalize_asset_kind(declared_kind) is not AssetKind(kind):
        raise ValueError(f"{kind} export kind mismatch: {declared_kind!r}")
    normalized["kind"] = kind
    return normalized


def export_asset_alias(
    method: str,
    params: Any,
    *,
    session_id: str = "",
    user_id: str = "",
) -> dict[str, Any]:
    """执行 ``agent_templates.export_local`` / ``agent_groups.export_local``。

    与 ``assets.export`` 共用定位、打包、短效下载签发与错误收敛，只固定 kind。
    """
    kind = EXPORT_ALIAS_KINDS.get(method)
    if kind is None:
        raise ValueError(f"unsupported export alias method: {method}")
    return export_asset(
        _normalize_export_alias_params(kind, params),
        session_id=session_id,
        user_id=user_id,
    )


def import_asset(params: Any) -> dict[str, Any]:
    """执行 assets.import，返回 ``{kind, id, pending_connectors?}``。"""
    parsed = parse_import_params(params)
    staged_path = _resolve_upload_path(Path(parsed["path"]))
    kind_hint: AssetKind | None = parsed.get("kind")

    work_dir = Path(tempfile.mkdtemp(prefix="jiuwenswarm_asset_import_"))
    try:
        extracted = extract_archive_safely(staged_path, work_dir / "unpacked")
        if extracted.root_name is None:
            raise AssetError(
                AssetErrorCode.INVALID_PACKAGE,
                "资产包必须为单层根目录结构（<id>/…）",
            )
        package_dir = work_dir / "unpacked" / extracted.root_name
        kind = _resolve_import_kind(kind_hint, package_dir)
        adapter = get_asset_adapter(kind)
        if adapter is None:
            # kind 显式给定但未注册（如预留的 plugin）：包本身合法，
            # 按无效资产包拒绝并提示类型不支持。
            raise AssetError(
                AssetErrorCode.INVALID_PACKAGE,
                f"资产类型 {kind.value} 暂不支持导入",
                details={"kind": kind.value},
            )
        outcome = adapter.import_package(package_dir)
        payload: dict[str, Any] = {
            "kind": kind.value,
            "id": validate_asset_id(outcome.asset_id),
        }
        if outcome.pending_connectors:
            payload["pending_connectors"] = list(outcome.pending_connectors)
        return payload
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        # 导入终态（成功或失败）后暂存包不再被本链路使用：服务端自清理，与
        # skills.import_upload 的服务端终态回收同构。前端 discard 仍保留，
        # 覆盖"上传后未发起导入"窗口；前端超时/断连（不确定终态）不释放、
        # discard 请求本身失败时由本清理兜底，不再残留到 TTL（#8399）。
        # assets 无"同名覆盖确认后复用同一路径二次导入"流程（前端提示删除
        # 后重试会重新上传），故无保留分支；discard_staged_package 幂等且
        # 自带防误删校验，失败不掩盖导入结果。
        try:
            discard_staged_package(str(staged_path))
        except OSError:
            logger.warning("[assets_import] staged package discard failed: %s", staged_path)


def stage_url_asset(params: Any, request: Any, *, limits: ArchiveLimits = ArchiveLimits()) -> dict[str, Any]:
    """执行 assets.stage_url：从本租户 OBS 预签名 URL 拉取资产包并写入暂存根。"""
    from jiuwenswarm.enterprise import is_enterprise

    if not is_enterprise():
        raise AssetError(
            AssetErrorCode.KIND_NOT_ALLOWED,
            "assets.stage_url is only available in enterprise edition",
        )
    parsed = parse_stage_url_params(params)
    from jiuwenswarm.common.obs_files import AttachmentStore, object_prefix
    from jiuwenswarm.enterprise.tenant.tenant_identity import extract_triple

    try:
        prefix = object_prefix(*extract_triple(request))
        data = AttachmentStore.from_env().read(parsed["url"], prefix)
    except ValueError as exc:
        raise AssetError(AssetErrorCode.UNSAFE_PATH, str(exc) or "attachment URL rejected") from exc

    def _write(dest: Path) -> None:
        dest.write_bytes(data)

    dest = store_staged_package(
        filename=parsed["name"], size_bytes=len(data), write=_write, limits=limits
    )
    return {"path": dest.as_posix()}


def stage_local_asset(params: Any, *, limits: ArchiveLimits = ArchiveLimits()) -> dict[str, Any]:
    """执行 assets.stage_local：把本机绝对路径的资产包复制进受控上传暂存根。

    桌面壳原生选择器/拖拽只给出本机路径，不经 HTTP multipart；本入口只做
    来源侧校验（本机真实文件、非符号链接、绝对路径），文件名/格式/体积
    防护与暂存落位走 ``staging.store_staged_package``——与 upload-temp
    同一实现、同一暂存根，返回 ``{path}`` 供前端统一调 ``assets.import``。

    接受任意本机绝对路径是有意设计，不视为越权面扩大：本 RPC 与被它替代
    的旧 ``agent_templates.import_local`` 同属本机管理面信任模型（详情页
    文件读取等既有 RPC 同样按客户端给出的路径读服务端文件），未引入既有
    RPC 面之外的新能力；且此处只收紧不放松——仅 .zip、拒符号链接、限额、
    复制入受控暂存根后 ``assets.import`` 只读暂存根，不再触碰原路径。
    暴露面在构造上收敛为 WS-only：本方法有意不注册 dispatch.HANDLERS、
    pod_rest_map 不声明 REST 路由，HTTP 北向不可达（旧
    ``agent_templates.import_local`` 同为 WS-only，暴露面持平）。
    远程部署若需收口「任意路径」类入参，应作为覆盖整个管理面 RPC 的
    统一加固任务（来源门控/白名单），不在本入口单点处理。

    检视曾建议在本入口加「允许根白名单」，未采纳，三点依据：其一，
    白名单轴会改坏桌面通道主场景——原生选择器/拖拽的合法返回包括外置卷
    与网络盘（``/Volumes/…``、``/media/…``、非系统盘符），按家目录或
    工作空间枚举无法穷尽；其二，它不解决所担心的问题——若远端调用方
    真能触达 WS 管理面，家目录白名单内（含本暂存根与导出产物）的
    全部 zip 依然暴露，正确轴是来源门控，而请求上下文今日没有可验证的
    本机来源锚点（回环地址/桌面壳认证），属跨模块管道工程；其三，单点
    加白名单不缩小暴露面——基线上 ``agent_templates.import_local`` 与
    ``agent_groups.import_local`` 仍注册于同一 WS 面、同样接受任意路径，
    本入口只收紧不放松，加固必须在管理面层面统一做。
    """
    parsed = parse_stage_local_params(params)
    source = Path(parsed["path"])
    if source.is_symlink():
        raise AssetError(AssetErrorCode.UNSAFE_PATH, "导入路径不得为符号链接")
    if not source.is_file():
        raise AssetError(AssetErrorCode.INVALID_PACKAGE, "本地文件不存在或不可读")
    try:
        size = source.stat().st_size
    except OSError:
        raise AssetError(AssetErrorCode.INVALID_PACKAGE, "本地文件不存在或不可读") from None

    def _copy(dest: Path) -> None:
        try:
            shutil.copyfile(source, dest)
        except OSError:
            raise AssetError(AssetErrorCode.INVALID_PACKAGE, "本地文件读取失败") from None

    dest = store_staged_package(
        filename=source.name, size_bytes=size, write=_copy, limits=limits
    )
    return {"path": dest.as_posix()}


def _resolve_upload_path(raw_path: Path) -> Path:
    """校验导入 path 来自受控上传暂存：非 symlink、根内、存在的 .zip。"""
    if raw_path.is_symlink():
        raise AssetError(AssetErrorCode.UNSAFE_PATH, "导入路径不得为符号链接")
    resolved = raw_path.resolve()
    upload_root = assets_upload_root().resolve()
    if not resolved.is_relative_to(upload_root):
        raise AssetError(
            AssetErrorCode.UNSAFE_PATH,
            "path 必须来自 /file-api/assets/upload-temp 返回的暂存路径",
        )
    if not resolved.is_file() or resolved.suffix.lower() != ".zip":
        raise AssetError(
            AssetErrorCode.INVALID_PACKAGE,
            "上传文件不存在或已过期，请重新上传",
        )
    return resolved


def _resolve_import_kind(
    kind_hint: AssetKind | None,
    package_dir: Path,
) -> AssetKind:
    from jiuwenswarm.enterprise import is_enterprise

    if not is_enterprise():
        return kind_hint if kind_hint is not None else _sniff_kind(package_dir)
    if kind_hint is None:
        raise AssetError(AssetErrorCode.KIND_REQUIRED, "enterprise assets.import requires kind")
    if kind_hint not in _ENTERPRISE_IMPORT_KINDS:
        raise AssetError(
            AssetErrorCode.KIND_NOT_ALLOWED,
            f"enterprise assets.import does not allow kind {kind_hint.value}",
            details={"kind": kind_hint.value},
        )
    try:
        sniffed = _sniff_kind(package_dir)
    except AssetError as exc:
        raise AssetError(
            AssetErrorCode.KIND_NOT_ALLOWED,
            "package content does not match the declared kind",
            details={"kind": kind_hint.value},
        ) from exc
    if sniffed != kind_hint:
        raise AssetError(
            AssetErrorCode.KIND_NOT_ALLOWED,
            "package content does not match the declared kind",
            details={"kind": kind_hint.value, "sniffed": sniffed.value},
        )
    return kind_hint


def _sniff_kind(package_dir: Path) -> AssetKind:
    """缺省 kind 时按适配器注册顺序嗅探；均不匹配按无效包拒绝。"""
    for kind in registered_asset_kinds():
        adapter = get_asset_adapter(kind)
        if adapter is None:
            continue
        try:
            if adapter.sniff_package(package_dir):
                return kind
        except Exception:  # noqa: BLE001 单个适配器嗅探失败不阻断其余 kind
            logger.warning(
                "[assets] sniff_package failed for kind=%s", kind.value, exc_info=True
            )
    raise AssetError(
        AssetErrorCode.INVALID_PACKAGE,
        "无法识别资产类型：包内缺少类型标记文件，请在导入时显式指定 kind",
    )
