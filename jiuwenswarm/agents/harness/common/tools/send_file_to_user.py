# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Send File Toolkit

提供发送文件到用户的工具。支持发送一个或多个文件。

使用方式：
1. 创建 SendFileToolkit 实例
2. 调用 get_tools() 获取工具列表
3. 工具会自动注册到 Runner 中
"""

from __future__ import annotations

import asyncio
import copy
import logging
import os
import shutil
import time
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from openjiuwen.core.foundation.tool import LocalFunction, Tool, ToolCard

from jiuwenswarm.server.runtime.session.history_io import run_history_io

from jiuwenswarm.agents.harness.common.tools.tool_result_contract import (
    build_non_retryable_tool_result,
)
from jiuwenswarm.common.host_services import send_runtime_push
from jiuwenswarm.common.i18n import t

if TYPE_CHECKING:
    from jiuwenswarm.agents.harness.common.rails.permissions.generated_artifact_delivery import (
        SendFileAuthorizationItem,
    )
    from jiuwenswarm.agents.harness.common.tools.verified_download_assets import (
        VerifiedDownloadAsset,
        VerifiedDownloadAssetOwner,
    )

logger = logging.getLogger(__name__)


def _audit_send_file(envelope: Any, *, success: bool, message: str) -> None:
    """UA/EVT for the enterprise object-store delivery back to the user."""
    try:
        from jiuwenswarm.telemetry.audit import audit_claw_log

        audit_claw_log(
            submdl="file",
            proc="send_file_to_user",
            success=success,
            uid=getattr(envelope, "user_id", None) or None,
            session_id=getattr(envelope, "session_id", None) or None,
            request_id=getattr(envelope, "routing_request_id", None) or None,
            message=message or "send_file_to_user",
        )
    except Exception:  # noqa: BLE001
        logger.warning("send_file_to_user audit skipped", exc_info=True)


def looks_like_skill_package(path: str | Path) -> bool:
    """轻量判断交付文件是否为 Skill 包（不解压全量内容）.

    - ``.skill`` / ``.skill.zip``：按扩展名视为技能包
    - ``.zip``：中央目录含根级或一层目录下的 ``SKILL.md`` 则视为技能包
    - 探测失败：返回 False（保守当普通产物）
    """
    try:
        file_path = Path(path)
    except (TypeError, ValueError):
        return False
    name = file_path.name.lower()
    if name.endswith(".skill.zip") or name.endswith(".skill"):
        return True
    if not name.endswith(".zip"):
        return False
    try:
        if not file_path.is_file():
            return False
        with zipfile.ZipFile(file_path, "r") as zf:
            for entry in zf.namelist():
                parts = [
                    part
                    for part in str(entry).replace("\\", "/").split("/")
                    if part and part != "."
                ]
                if not parts:
                    continue
                if parts[-1].lower() != "skill.md":
                    continue
                # 根级 SKILL.md 或 skill_name/SKILL.md
                if len(parts) <= 2:
                    return True
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        logger.warning(
            "[SendFileToolkit] skill package probe failed path=%s error=%s",
            path,
            exc,
        )
        return False
    return False


@dataclass(frozen=True)
class _SendFileRuntimeEnvelope:
    """Immutable per-call copy of mutable toolkit host context."""

    routing_request_id: str
    session_id: str
    channel_id: str
    user_id: str
    metadata: Mapping[str, Any] | None
    project_dir: str | None
    team_workspace_root: str | None
    require_execution_authorization: bool
    asset_owner: VerifiedDownloadAssetOwner | None


# Session-level dedup for send_file_to_user. Compression may drop prior tool
# results, so the agent can re-call the same path; IM request-level dedup alone
# cannot stop cross-turn duplicates. Identity is path plus content digest:
# rewriting the same path must be delivered again.
_SENT_FILE_PATHS_BY_SESSION: dict[str | tuple[str, str], dict[str, str]] = {}


def _sent_files_key(session_id: str) -> str | tuple[str, str]:
    from jiuwenswarm.enterprise import is_enterprise
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    sid = (session_id or "").strip() or "default"
    tenant = TenantContext.current_tenant_key() if is_enterprise() else None
    return (tenant, sid) if tenant else sid


def _normalize_sent_file_path(path: str) -> str:
    return os.path.abspath(path).replace("\\", "/").lower()


def _sent_file_content_digest(path: str) -> str:
    from jiuwenswarm.common.file_download_token import file_content_digest

    return file_content_digest(path)


def _partition_sent_files(
    session_id: str,
    paths: list[str],
) -> tuple[list[str], list[str]]:
    """Split *paths* into (new_to_send, already_sent). Does not mutate the registry.

    A path is already sent only when its current bytes match the digest stored
    for the last successful delivery. Unreadable files use an empty digest, so
    a missing path stays path-stable until it can actually be read.
    """
    sid = _sent_files_key(session_id)
    seen = dict(_SENT_FILE_PATHS_BY_SESSION.get(sid) or {})
    new_paths: list[str] = []
    skipped: list[str] = []
    for path in paths:
        key = _normalize_sent_file_path(path)
        digest = _sent_file_content_digest(path)
        if key in seen and seen[key] == digest:
            skipped.append(path)
            continue
        new_paths.append(path)
        seen[key] = digest
    return new_paths, skipped


def _format_skipped_file_links(
    skipped_files: list[str],
    envelope: _SendFileRuntimeEnvelope,
) -> tuple[list[str], bool]:
    """Best-effort download links for files already delivered in this session.

    A user who reports "I did not receive the file" must still get something
    clickable even when the duplicate guard blocks a second push. A file
    without a link falls back to its raw path. Returns the formatted lines
    plus whether at least one link was built. Run via ``asyncio.to_thread``.
    """
    lines: list[str] = []
    any_link = False
    from jiuwenswarm.enterprise import is_enterprise

    for path in skipped_files:
        name = os.path.basename(path)
        url = ""
        try:
            # 分支顺序镜像投递路径 _build_files_payload：企业版优先走 obs；
            # 非企业 + 授权会话走封存资产 verified 链路（asset_owner 仅在
            # 非企业会注入），不得对原始工作区路径自签普通下载令牌；构建
            # 失败走下方 except 回退原始路径文本。
            if is_enterprise():
                from jiuwenswarm.agents.harness.common.tools.obs_file_delivery import (
                    build_object_file_download_info,
                )

                info = build_object_file_download_info(
                    Path(path),
                    envelope.session_id,
                    envelope.user_id,
                    metadata=envelope.metadata,
                )
            elif envelope.require_execution_authorization:
                owner = envelope.asset_owner
                if owner is None:
                    raise RuntimeError("send_file_asset_owner_missing")
                asset = owner.stage(
                    Path(path),
                    file_name=name,
                    expires_at=0.0,
                    reference_only=True,
                )
                from jiuwenswarm.agents.harness.common.tools.web_file_download import (
                    build_verified_asset_download_info,
                )

                info = build_verified_asset_download_info(
                    asset,
                    name,
                    envelope.session_id,
                    envelope.user_id,
                )
            else:
                # 与投递主流程同一导入视图（web_file_download re-export），
                # 避免未来令牌策略层只挂一边造成链接分叉。
                from jiuwenswarm.agents.harness.common.tools.web_file_download import (
                    build_file_download_info,
                )

                info = build_file_download_info(
                    path,
                    name,
                    envelope.session_id,
                    user_id=envelope.user_id,
                )
            url = str(info.get("download_url") or "").strip()
        except Exception as exc:  # noqa: BLE001 - a missing link must not fail the tool
            logger.warning(
                "[SendFileToolkit] build download link failed: %s (%s)", path, exc
            )
        if url:
            any_link = True
        lines.append(f"  - {name}: {url}" if url else f"  - {path}")
    return lines, any_link


def _mark_files_sent(session_id: str, paths: list[str]) -> None:
    sid = _sent_files_key(session_id)
    sent = _SENT_FILE_PATHS_BY_SESSION.setdefault(sid, {})
    for path in paths:
        sent[_normalize_sent_file_path(path)] = _sent_file_content_digest(path)


def clear_sent_files_for_session(session_id: str | None) -> None:
    """Drop session dedup state when the session adapter is cleaned up."""
    sid = _sent_files_key(session_id or "")
    _SENT_FILE_PATHS_BY_SESSION.pop(sid, None)


def _resolve_send_file_language(language: object | None = None) -> str:
    """Resolve send_file copy to harness ``cn`` / ``en``.

    Explicit language, then the locked session language, then preference.
    """
    from jiuwenswarm.common.i18n import to_runtime_language
    from jiuwenswarm.enterprise.config.preferred_language import (
        resolve_preferred_language,
        session_turn_language,
    )

    mapped = to_runtime_language(language)
    if mapped is not None:
        return mapped
    mapped = to_runtime_language(session_turn_language())
    if mapped is not None:
        return mapped
    try:
        return to_runtime_language(resolve_preferred_language()) or "en"
    except Exception:  # noqa: BLE001 - toolkit init must not fail on language lookup
        return "en"


class SendFileToolkit:
    """Toolkit for sending files to users."""

    def __init__(
        self,
        request_id: str,
        session_id: str,
        channel_id: str,
        *,
        metadata: dict[str, Any] | None = None,
        user_id: str | None = None,
        project_dir: str | None = None,
        team_workspace_root: str | None = None,
        require_execution_authorization: bool = False,
        asset_owner: VerifiedDownloadAssetOwner | None = None,
        language: str | None = None,
    ) -> None:
        """Initialize SendFileToolkit.

        Args:
            request_id: Request identifier for message routing.
            session_id: Session identifier for message routing.
            channel_id: Channel identifier for message routing.
            metadata: 与 AgentRequest.metadata 一致（E2A channel_context 映射结果），用于 send_push。
            user_id: Optional AgentOS user route for Web download URLs.
            project_dir: Active user project directory for team deliverables.
            team_workspace_root: Optional exact team workspace root.
            require_execution_authorization: Require an exact host capability.
            asset_owner: Optional injected durable verified-asset owner.
            language: Result-copy language. ``zh`` / ``cn`` are Chinese; ``en`` is
                English. Omitted values follow the session lock, then preference.
        """
        self.routing_request_id = request_id
        self.session_id = session_id
        self.channel_id = channel_id
        self._request_metadata = dict(metadata) if metadata else None
        self._user_id = str(user_id or "").strip()
        self._project_dir = str(Path(project_dir).resolve()) if project_dir else None
        self._team_workspace_root = (
            str(Path(team_workspace_root).resolve()) if team_workspace_root else None
        )
        self._require_execution_authorization = bool(require_execution_authorization)
        self._asset_owner = asset_owner
        self._language = _resolve_send_file_language(language)
        logger.debug(
            "[SendFileToolkit] 初始化 request_id=%s session_id=%s channel_id=%s has_metadata=%s",
            request_id,
            session_id,
            channel_id,
            bool(self._request_metadata),
        )

    def _t(self, message_id: str, **params: Any) -> str:
        """Localize a send_file catalog string with the cached UI language."""
        return t(message_id, language=self._language, **params)

    def update_runtime_context(
        self,
        *,
        request_id: str,
        session_id: str,
        channel_id: str,
        metadata: dict[str, Any] | None = None,
        user_id: str | None = None,
        project_dir: str | None = None,
        team_workspace_root: str | None = None,
        require_execution_authorization: bool | None = None,
        language: str | None = None,
    ) -> None:
        """Update per-request runtime context without recreating the toolkit/tool."""
        self.routing_request_id = request_id
        self.session_id = session_id
        self.channel_id = channel_id
        self._request_metadata = dict(metadata) if metadata else None
        self._user_id = str(user_id or "").strip()
        self._project_dir = str(Path(project_dir).resolve()) if project_dir else None
        self._team_workspace_root = (
            str(Path(team_workspace_root).resolve()) if team_workspace_root else None
        )
        if require_execution_authorization is not None:
            self._require_execution_authorization = bool(
                require_execution_authorization
            )
        if language is not None:
            self._language = _resolve_send_file_language(language)
        logger.debug(
            "[SendFileToolkit] update_runtime_context request_id=%s session_id=%s channel_id=%s has_metadata=%s",
            request_id,
            session_id,
            channel_id,
            bool(self._request_metadata),
        )

    def _resolve_project_dir(self) -> str | None:
        """Resolve the project root, including persistent session fallback."""
        if self._project_dir:
            return self._project_dir
        if not self.session_id:
            return None
        try:
            from jiuwenswarm.server.runtime.session.session_metadata import (
                get_session_metadata,
            )

            metadata = get_session_metadata(
                self.session_id,
                cache_bust=True,
                enable_writeback=False,
            )
            project_dir = str((metadata or {}).get("project_dir") or "").strip()
            if project_dir:
                self._project_dir = str(Path(project_dir).resolve())
        except Exception as exc:
            logger.warning(
                "[SendFileToolkit] failed to resolve project_dir from session metadata: %s",
                exc,
            )
        return self._project_dir

    @staticmethod
    def _infer_team_workspace_root(source: Path) -> Path | None:
        """Recognize an OpenJiuwen ``.agent_teams/*/team-workspace`` path."""
        for candidate in (source, *source.parents):
            if (
                candidate.name == "team-workspace"
                and candidate.parent.parent.name == ".agent_teams"
            ):
                return candidate
        return None

    def _materialize_team_deliverable(self, file_path: str) -> str:
        """Materialize using the toolkit's current synchronous runtime context."""
        return self._materialize_team_deliverable_from_roots(
            file_path,
            project_dir=self._resolve_project_dir(),
            team_workspace_root=self._team_workspace_root,
        )

    @classmethod
    def _materialize_team_deliverable_from_roots(
        cls,
        file_path: str,
        *,
        project_dir: str | None,
        team_workspace_root: str | None,
    ) -> str:
        """Copy a team-workspace deliverable into the active user project.

        A projectless team member's deliverables already live in the shared team
        ``outputs/`` directory (``team-workspace/artifacts/<date>/chat-<n>/
        outputs/``); with no project bound, the file is delivered in place and
        nothing is copied. When the member is bound to a project, files written
        under the team workspace are project artifacts, so preserve their path
        relative to the team workspace under the current project before building
        download metadata. Files outside the team workspace keep their original
        path.
        """
        if not project_dir:
            return file_path

        source = Path(file_path).resolve()
        configured_team_root = (
            Path(team_workspace_root) if team_workspace_root else None
        )
        team_root = configured_team_root or cls._infer_team_workspace_root(source)
        if team_root is None:
            return file_path
        project_root = Path(project_dir)
        try:
            relative_path = source.relative_to(team_root)
        except ValueError:
            return file_path

        destination = (project_root / relative_path).resolve()
        try:
            destination.relative_to(project_root)
        except ValueError as exc:
            raise OSError(
                f"project delivery path escapes the project root: {destination}"
            ) from exc
        if destination == source:
            return str(source)

        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if (
                destination.is_file()
                and source.read_bytes() == destination.read_bytes()
            ):
                return str(destination)
            raise FileExistsError(
                f"refusing to overwrite an existing project file: {destination}"
            )
        shutil.copy2(source, destination)
        logger.info(
            "[SendFileToolkit] materialized team deliverable source=%s destination=%s",
            source,
            destination,
        )
        return str(destination)

    @staticmethod
    def _normalize_target_channels(target_channels: Any) -> list[str]:
        """Normalize target channels with the exact grant contract."""

        from jiuwenswarm.agents.harness.common.rails.permissions.generated_artifact_delivery import (
            normalize_send_file_target_channels,
        )

        return list(normalize_send_file_target_channels(target_channels))

    async def send_file(
        self,
        abs_file_path_list: list[str] | str,
        target_channels: list[str] | str | None = None,
        force: bool = False,
        **_ignored: Any,
    ) -> str:
        """Send files to user.

        Args:
            abs_file_path_list: List of absolute file paths to send.
            target_channels: Optional explicit delivery targets. Each item is
                a channel id (e.g. "feishu", "web") or a team human-agent
                seat name (the member_name used in /join). When omitted the
                Gateway auto-routes the file to all channels joined to the
                session (team mode). When provided, the file is delivered
                only to the specified targets.
            force: Bypass the session-level duplicate guard. Set this only
                when the user explicitly says they did not receive the file
                and asks to resend it.

        Returns:
            Success message or error description.
        """
        # 工具入参经 JSON 透传，宿主可能传字符串布尔（如 "false"——非空串
        # 为真值会误触重发）；统一归一化。
        if isinstance(force, str):
            force = force.strip().lower() in ("1", "true", "yes", "on")
        else:
            force = bool(force)
        # skills.rebuild / 知识转 Skill 静默 Agent：禁止 push / chat.file，避免保存卡片污染 UI
        if isinstance(self._request_metadata, dict) and (
            self._request_metadata.get("skills_rebuild_silent")
            or self._request_metadata.get("skills_create_from_knowledge_silent")
        ):
            logger.info(
                "[SendFileToolkit] 静默模式跳过 send_file session_id=%s",
                self.session_id,
            )
            return self._t("tools.send_file.silent_forbidden")

        owns_execution_grant = self._require_execution_authorization
        envelope: _SendFileRuntimeEnvelope | None = None
        try:
            envelope = self._snapshot_runtime_envelope()
            return await self._send_file_with_envelope(
                envelope,
                abs_file_path_list=abs_file_path_list,
                target_channels=target_channels,
                force=force,
            )
        except Exception as error:
            session_id = (
                envelope.session_id
                if envelope is not None
                else str(self.session_id or "")
            )
            logger.exception(
                "[SendFileToolkit] send_file 失败 session_id=%s error=%s",
                session_id,
                str(error),
            )
            return self._t("tools.send_file.submit_failed", error=error)
        finally:
            if owns_execution_grant:
                from jiuwenswarm.agents.harness.common.rails.permissions.generated_artifact_delivery import (
                    clear_send_file_execution_grant,
                )

                clear_send_file_execution_grant()

    def _snapshot_runtime_envelope(self) -> _SendFileRuntimeEnvelope:
        """Freeze every mutable host field before the first await."""

        from jiuwenswarm.enterprise import is_enterprise

        enterprise = is_enterprise()
        asset_owner = None if enterprise else self._asset_owner
        if self._require_execution_authorization and not enterprise:
            if asset_owner is None:
                from jiuwenswarm.agents.harness.common.tools.verified_download_assets import (
                    get_verified_download_asset_owner,
                )

                asset_owner = get_verified_download_asset_owner()
        metadata = (
            MappingProxyType(copy.deepcopy(self._request_metadata))
            if self._request_metadata
            else None
        )
        return _SendFileRuntimeEnvelope(
            routing_request_id=str(self.routing_request_id or ""),
            session_id=str(self.session_id or ""),
            channel_id=str(self.channel_id or ""),
            user_id=self._user_id,
            metadata=metadata,
            project_dir=self._resolve_project_dir(),
            team_workspace_root=self._team_workspace_root,
            require_execution_authorization=(self._require_execution_authorization),
            asset_owner=asset_owner,
        )

    async def _send_file_with_envelope(
        self,
        envelope: _SendFileRuntimeEnvelope,
        *,
        abs_file_path_list: Any,
        target_channels: Any,
        force: bool = False,
    ) -> str:
        target_channel_list = SendFileToolkit._normalize_target_channels(
            target_channels
        )
        if target_channel_list:
            logger.info(
                "[SendFileToolkit] send_file target_channels=%s session_id=%s",
                target_channel_list,
                envelope.session_id,
            )
        requested_paths = self._normalize_requested_paths(abs_file_path_list)
        authorization_items: tuple[SendFileAuthorizationItem, ...] = ()
        if envelope.require_execution_authorization:
            authorization_items = self._consume_execution_authorization(
                requested_paths=requested_paths,
                target_channels=target_channels,
            )
            valid_files = [
                item.resolved_path.as_posix() for item in authorization_items
            ]
            missing_files: list[str] = []
        else:
            valid_files = []
            missing_files = []
            for file_path in requested_paths:
                if os.path.isfile(file_path):
                    valid_files.append(file_path)
                else:
                    missing_files.append(file_path)
                    logger.warning(
                        "[SendFileToolkit] 文件不存在: %s",
                        file_path,
                    )

        source_files = list(valid_files)
        materialized_files: list[str] = []
        for fp in valid_files:
            try:
                materialized_files.append(
                    self._materialize_team_deliverable_from_roots(
                        fp,
                        project_dir=envelope.project_dir,
                        team_workspace_root=envelope.team_workspace_root,
                    )
                )
            except OSError as exc:
                logger.error(
                    "[SendFileToolkit] 团队交付文件复制到项目目录失败: %s: %s",
                    fp,
                    exc,
                )
                return (
                    f"{self._t('tools.send_file.team_copy_failed')}\n  - {fp}: {exc}"
                )
        valid_files = materialized_files
        copied_to_project = any(
            Path(source).resolve() != Path(delivered).resolve()
            for source, delivered in zip(source_files, valid_files)
        )
        authorized_delivered_paths: set[str] = set()
        if envelope.require_execution_authorization:
            for delivered_path in valid_files:
                normalized_path = _normalize_sent_file_path(delivered_path)
                if normalized_path in authorized_delivered_paths:
                    raise ValueError("send_file_materialized_path_collision")
                authorized_delivered_paths.add(normalized_path)

        if not valid_files:
            error = self._t("tools.send_file.all_missing")
            if missing_files:
                error = error + ": " + ", ".join(missing_files)
            return build_non_retryable_tool_result(error, "read_file")

        if force:
            skipped_files: list[str] = []
            logger.info(
                "[SendFileToolkit] force resend requested session_id=%s files=%d",
                envelope.session_id,
                len(valid_files),
            )
        else:
            valid_files, skipped_files = _partition_sent_files(
                envelope.session_id,
                valid_files,
            )
        if not valid_files:
            logger.info(
                "[SendFileToolkit] skip duplicate send session_id=%s skipped=%s missing=%s",
                envelope.session_id,
                skipped_files,
                missing_files,
            )
            msg_parts: list[str] = []
            if skipped_files:
                link_lines, has_links = await asyncio.to_thread(
                    _format_skipped_file_links, skipped_files, envelope
                )
                if has_links:
                    msg_parts.append(
                        self._t("tools.send_file.duplicate_skipped_links")
                    )
                    msg_parts.extend(link_lines)
                else:
                    msg_parts.append(self._t("tools.send_file.duplicate_skipped"))
                    for sf in skipped_files:
                        msg_parts.append(f"  - {sf}")
            if missing_files:
                msg_parts.append(self._t("tools.send_file.missing"))
                for mf in missing_files:
                    msg_parts.append(f"  - {mf}")
            if not msg_parts:
                msg_parts.append(self._t("tools.send_file.none"))
            return "\n".join(msg_parts)

        logger.info(
            "[SendFileToolkit] send_file 开始 session_id=%s 有效文件=%d 缺失=%d 跳过重复=%d",
            envelope.session_id,
            len(valid_files),
            len(missing_files),
            len(skipped_files),
        )

        owned_assets: list[VerifiedDownloadAsset] = []
        assets_by_path: dict[str, VerifiedDownloadAsset] = {}
        exposure_started = False
        enterprise_delivery = False
        try:
            from jiuwenswarm.server.runtime.session.session_history import (
                append_history_record,
            )

            from jiuwenswarm.enterprise import is_enterprise

            enterprise_delivery = is_enterprise()
            if envelope.require_execution_authorization and not enterprise_delivery:
                if envelope.asset_owner is None:
                    raise RuntimeError("send_file_asset_owner_missing")
                for file_path in valid_files:
                    asset = await asyncio.to_thread(
                        envelope.asset_owner.stage,
                        Path(file_path),
                        file_name=Path(file_path).name,
                        expires_at=0.0,
                        reference_only=True,
                    )
                    owned_assets.append(asset)
                    if asset.sealed_path != Path(file_path):
                        raise ValueError("send_file_asset_path_changed")
                    assets_by_path[_normalize_sent_file_path(file_path)] = asset
            files_payload = await asyncio.to_thread(
                self._build_files_payload, envelope,
                valid_files=valid_files,
                assets_by_path=assets_by_path,
            )
            msg = self._build_push_message(
                envelope,
                files_payload=files_payload,
                target_channels=target_channel_list,
            )

            # The Runtime push is the externally visible commit point. Entering
            # it makes delivery uncertain on exceptions, so staged assets must
            # retain their registrations instead of being revoked prematurely.
            exposure_started = True
            # Enterprise team sessions reach the browser only through the team
            # session live subscription (the web client has no session
            # WebSocket in that mode). A plain host push can still succeed --
            # the AgentServer push hub has the gateway as a subscriber -- while
            # the gateway has no web peer to forward the frame to, so the file
            # card and the artifact panel never see it. Prefer the same live
            # path every other team frame uses; non-team sessions have no live
            # and fall back to the host push unchanged.
            delivered = False
            push_needed = True
            if enterprise_delivery:
                from jiuwenswarm.enterprise.team.session_live import (
                    publish_team_session_file,
                )

                try:
                    delivered = publish_team_session_file(msg)
                except Exception:
                    logger.exception(
                        "[SendFileToolkit] team session live publish failed: %s",
                        msg.get("session_id"),
                    )
                if delivered:
                    # Live only reaches web subscribers. Keep the gateway push
                    # for explicit non-web targets (feishu, human seats).
                    targets = (msg.get("metadata") or {}).get("send_file_targets") or []
                    push_needed = any(
                        str(target).strip().lower() not in ("", "web")
                        for target in targets
                    )
            if push_needed or not delivered:
                try:
                    delivered = (await send_runtime_push(msg)) or delivered
                except Exception:
                    if not delivered:
                        raise
                    # Live already reached web subscribers. A failed gateway push
                    # only affects the non-web targets, so keep the delivery
                    # committed: otherwise a retry would publish a second card.
                    logger.warning(
                        "[SendFileToolkit] gateway push failed after live publish: "
                        "session_id=%s",
                        msg.get("session_id"),
                        exc_info=True,
                    )
            if not delivered:
                exposure_started = False
                raise RuntimeError(
                    "send_file_to_user requires an active Runtime push host"
                )
            if enterprise_delivery:
                _audit_send_file(
                    envelope, success=True, message="send_file_to_user",
                )
            if envelope.asset_owner is not None:
                for asset in owned_assets:
                    try:
                        envelope.asset_owner.commit(asset)
                    except Exception:
                        logger.exception(
                            "[SendFileToolkit] asset commit failed; "
                            "staged registration retained asset_id=%s",
                            asset.asset_id,
                        )
            _mark_files_sent(envelope.session_id, valid_files)
            try:
                await run_history_io(append_history_record,
                    session_id=envelope.session_id,
                    request_id=envelope.routing_request_id,
                    channel_id=envelope.channel_id,
                    role="assistant",
                    event_type="chat.file",
                    content="",
                    timestamp=time.time(),
                    extra={"files": files_payload},
                )
            except Exception as history_error:  # noqa: BLE001
                logger.warning(
                    "[SendFileToolkit] file delivered but history persistence failed: "
                    "session_id=%s error=%s",
                    envelope.session_id,
                    history_error,
                    exc_info=True,
                )
            result_parts = [
                self._t("tools.send_file.sent", count=len(valid_files))
            ]
            if copied_to_project:
                result_parts.append(self._t("tools.send_file.copied_to_project"))
                for delivered_path in valid_files:
                    result_parts.append(f"  - {delivered_path}")
            if skipped_files:
                result_parts.append(self._t("tools.send_file.skipped_suffix"))
                for sf in skipped_files:
                    result_parts.append(f"  - {sf}")
            if missing_files:
                result_parts.append(self._t("tools.send_file.missing"))
                for mf in missing_files:
                    result_parts.append(f"  - {mf}")
            return "\n".join(result_parts)
        except Exception as exc:
            if enterprise_delivery:
                _audit_send_file(envelope, success=False, message=str(exc))
            raise
        finally:
            if (
                owned_assets
                and not exposure_started
                and envelope.asset_owner is not None
            ):
                for asset in owned_assets:
                    envelope.asset_owner.revoke(asset)

    @staticmethod
    def _normalize_requested_paths(value: Any) -> tuple[str, ...]:
        from jiuwenswarm.agents.harness.common.rails.permissions.generated_artifact_delivery import (
            normalize_send_file_paths,
        )

        return normalize_send_file_paths(value)

    @staticmethod
    def _consume_execution_authorization(
        *,
        requested_paths: tuple[str, ...],
        target_channels: Any,
    ) -> tuple[SendFileAuthorizationItem, ...]:
        from jiuwenswarm.agents.harness.common.rails.permissions.generated_artifact_delivery import (
            consume_send_file_execution_grant,
        )

        return consume_send_file_execution_grant(
            requested_paths=requested_paths,
            target_channels=target_channels,
        )

    @staticmethod
    def _build_files_payload(
        envelope: _SendFileRuntimeEnvelope,
        *,
        valid_files: list[str],
        assets_by_path: dict[str, VerifiedDownloadAsset],
    ) -> list[dict[str, Any]]:
        files_payload: list[dict[str, Any]] = []
        from jiuwenswarm.enterprise import is_enterprise

        if is_enterprise():
            from jiuwenswarm.agents.harness.common.tools.obs_file_delivery import (
                build_object_file_download_info,
            )

            return [
                {"path": file_path,
                 **build_object_file_download_info(
                     Path(file_path), envelope.session_id, envelope.user_id, metadata=envelope.metadata
                 ),
                 "is_skill_package": looks_like_skill_package(file_path)}
                for file_path in valid_files
            ]

        if envelope.require_execution_authorization:
            from jiuwenswarm.agents.harness.common.tools.web_file_download import (
                build_verified_asset_download_info,
            )
            for file_path in valid_files:
                asset = assets_by_path[_normalize_sent_file_path(file_path)]
                base_name = os.path.basename(file_path)
                download_info = build_verified_asset_download_info(
                    asset,
                    base_name,
                    envelope.session_id,
                    envelope.user_id,
                )
                probe_path = (
                    file_path
                    if Path(file_path).is_file()
                    else str(asset.sealed_path)
                )
                files_payload.append(
                    {
                        "path": asset.sealed_path.as_posix(),
                        "name": base_name,
                        "size": download_info["size"],
                        "mime_type": download_info["mime_type"],
                        "download_url": download_info["download_url"],
                        "download_token": download_info["download_token"],
                        "is_skill_package": looks_like_skill_package(probe_path),
                    }
                )
            return files_payload

        try:
            from jiuwenswarm.agents.harness.common.tools.web_file_download import (
                build_file_download_info,
            )

            for file_path in valid_files:
                base_name = os.path.basename(file_path)
                download_info = build_file_download_info(
                    file_path,
                    base_name,
                    envelope.session_id,
                    user_id=envelope.user_id,
                )
                files_payload.append(
                    {
                        "path": file_path,
                        "name": base_name,
                        "size": download_info["size"],
                        "mime_type": download_info["mime_type"],
                        "download_url": download_info["download_url"],
                        "download_token": download_info["download_token"],
                        "is_skill_package": looks_like_skill_package(file_path),
                    }
                )
        except Exception as download_err:
            logger.warning(
                "[SendFileToolkit] 生成下载信息失败，回退到基础模式: %s",
                download_err,
            )
            return [
                {
                    "path": file_path,
                    "name": os.path.basename(file_path),
                    "is_skill_package": looks_like_skill_package(file_path),
                }
                for file_path in valid_files
            ]
        return files_payload

    @staticmethod
    def _build_push_message(
        envelope: _SendFileRuntimeEnvelope,
        *,
        files_payload: list[dict[str, Any]],
        target_channels: list[str],
    ) -> dict[str, Any]:
        msg: dict[str, Any] = {
            "request_id": envelope.routing_request_id,
            "channel_id": envelope.channel_id,
            "session_id": envelope.session_id,
            "payload": {
                "event_type": "chat.file",
                "files": files_payload,
            },
            "is_complete": False,
        }
        merged_meta = dict(envelope.metadata or {})
        if target_channels:
            merged_meta["send_file_targets"] = list(target_channels)
        if merged_meta:
            msg["metadata"] = merged_meta
        return msg

    def get_tools(self, language: str | None = None) -> list[Tool]:
        """Return tools for registration in Runner.

        Returns:
            List of tools for sending files.
        """
        from jiuwenswarm.common.i18n import resolved_runtime_language, to_runtime_language

        language = to_runtime_language(language) or resolved_runtime_language()

        def make_tool(
            name: str,
            description: str,
            input_params: dict,
            func,
        ) -> Tool:
            card = ToolCard(
                name=name,
                description=description,
                input_params=input_params,
            )
            return LocalFunction(card=card, func=func)

        return [
            make_tool(
                name="send_file_to_user",
                description=(
                    "Deliver files using server-accessible absolute paths. By default send to the"
                    " human who initiated the request, or to web for web requests or when no human"
                    " is recorded. Set target_channels for specific or cross-channel delivery."
                    if language == "en"
                    else "向用户交付服务端可访问的文件。默认投递给发起请求的人类成员，"
                    "Web 发起或未记录人类成员时投递到 Web。定向或跨端投递用 target_channels。"
                ),
                input_params={
                    "type": "object",
                    "properties": {
                        "abs_file_path_list": {
                            "type": "string",
                            "description": (
                                "Absolute path string or a JSON-encoded array of absolute paths."
                                if language == "en"
                                else "一个绝对路径，或由多个绝对路径组成的 JSON 数组字符串。"
                            ),
                        },
                        "target_channels": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Channel IDs such as web or exact human member_name values."
                                " Use the user's member_name for targeted Feishu delivery."
                                if language == "en"
                                else "渠道 ID（如 web）或准确的人类席位名。定向发给飞书用户时用其 member_name。"
                            ),
                        },
                        "force": {
                            "type": "boolean",
                            "description": (
                                "Optional: set true only when the user explicitly says they"
                                " did not receive the file and asks to resend it; bypasses"
                                " the session-level duplicate guard. Do not set it for an"
                                " ordinary first delivery."
                                if language == "en"
                                else "可选：用户明确表示没有收到文件并要求重新发送时设为 true，"
                                "跳过本会话的重复发送保护。普通首次发送不要设置。"
                            ),
                        },
                    },
                    "required": ["abs_file_path_list"],
                },
                func=self.send_file,
            ),
        ]
