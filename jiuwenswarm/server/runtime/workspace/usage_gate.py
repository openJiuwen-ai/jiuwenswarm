# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业附件物化前的配额门禁：读库内新鲜用量判定，不做全量目录统计。"""

from __future__ import annotations

import logging
from pathlib import Path

from jiuwenswarm.common.workspace.quota import (
    WORKSPACE_QUOTA_EXCEEDED,
    QuotaGateDecision,
    WorkspaceQuotaExceeded,
    check_workspace_write,
    get_cached_used,
    is_workspace_quota_enabled,
    mark_usage_active,
    resolve_effective_quota,
    resolve_tenant_root,
)

logger = logging.getLogger(__name__)


def tenant_root_from_workspace_dir(workspace_dir: Path | str) -> Path:
    """从物化目标目录推导其所属租户根。

    目标目录可能被请求中的 project_dir 覆盖到更深层，甚至指向其他
    租户根下的目录；沿目录向上找 ``agent/jiuwenclaw_workspace`` 结构
    （其上级即租户根），使满额判定与用量登记对准实际写入的根。

    找不到该结构时回退到请求绑定的租户根（未绑定时为多租户默认根），
    不用祖先目录——祖先可能是文件系统根等与租户空间无关的位置，
    会导致后台统计范围错误。
    """
    cur = Path(workspace_dir)
    try:
        cur = cur.resolve()
    except OSError:
        pass
    for _ in range(8):
        if cur.name == "jiuwenclaw_workspace" and cur.parent.name == "agent":
            return cur.parent.parent
        if cur.parent == cur:
            break
        cur = cur.parent
    return resolve_tenant_root()


async def fetch_workspace_usage_bytes(
    *,
    user_id: str = "",
    group_id: str = "",
    bot_id: str = "",
) -> int | None:
    """读取库内最近一次统计上报的用量；未装配或无记录返回 ``None``。

    按 user_id + bot_id 查询：身份中的 group_id 可有可无，精确三元组
    命中优先，否则取同用户同 Bot 各记录中的最大值（封顶取大更安全）。
    """
    uid = str(user_id or "").strip()
    gid = str(group_id or "").strip()
    bid = str(bot_id or "").strip()
    if not uid or not bid:
        logger.warning(
            "[workspace.quota] usage query skipped: missing identity "
            "(user_id=%r bot_id=%r)",
            user_id,
            bot_id,
        )
        return None
    try:
        from jiuwenswarm.server.runtime.enterprise_config import db_queries

        rows = await db_queries.list_records(
            "workspace_quota_usage",
            filters={"user_id": uid, "bot_id": bid},
        )
    except Exception:  # noqa: BLE001
        logger.warning("[workspace.quota] read usage cache failed", exc_info=True)
        return None
    best: int | None = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            value = max(0, int(row.get("used_bytes") or 0))
        except (TypeError, ValueError):
            continue
        if gid and str(row.get("group_id") or "").strip() == gid:
            return value
        if best is None or value > best:
            best = value
    return best


async def check_workspace_materialize_quota(
    *,
    additional_bytes: int = 0,
    tenant_root: Path | str | None = None,
    user_id: str = "",
    group_id: str = "",
    bot_id: str = "",
) -> None:
    """附件物化前的配额检查。

    用量取「库内记录值」与「本进程缓存值」的较大者：库内值由网关在
    前端查询用量/删除文件等操作时写入（快照），本进程缓存由各实例的
    后台统计任务周期刷新（不落库），两者取大可覆盖跨实例冷启动窗口。
    给定的用量值直接参与满额判定，全程不做目录统计——物化发生在
    消息处理路径上，任何全量统计都会拖慢带附件的消息。

    库内无记录且缓存为冷时按未满处理（尚未统计过的空间不应被拦）。
    已满额，或计入附件字节数后将超过上限的，抛 ``WorkspaceQuotaExceeded``。
    """
    if not is_workspace_quota_enabled():
        return
    root = resolve_tenant_root(tenant_root)
    # 登记活跃根，后台统计任务据此周期刷新本进程缓存（纯内存登记，无 I/O）。
    mark_usage_active(root, user_id=user_id, group_id=group_id, bot_id=bot_id)
    used = await fetch_workspace_usage_bytes(
        user_id=user_id,
        group_id=group_id,
        bot_id=bot_id,
    )
    cached = get_cached_used(root)
    if used is None or cached > used:
        used = cached
    # 已满额时无论本次字节多少都拒绝；附件大小字段缺失（0 字节）不豁免。
    snap = resolve_effective_quota(
        used_bytes=used,
        tenant_root=root,
        user_id=user_id,
        group_id=group_id,
        bot_id=bot_id,
    )
    if snap.status == "block":
        raise WorkspaceQuotaExceeded(
            decision=QuotaGateDecision(
                allowed=False,
                status=snap.status,
                detail=WORKSPACE_QUOTA_EXCEEDED,
                snapshot=snap,
            )
        )
    # 附件大小字段存在时，把待下载字节数计入超限判定。
    check_workspace_write(
        additional_bytes=additional_bytes,
        tenant_root=root,
        user_id=user_id,
        group_id=group_id,
        bot_id=bot_id,
        used_bytes=used,
    )
