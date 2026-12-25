# coding: utf-8

"""企业 swarmflow 集群策略（``team_swarmflow_policy``）读取封装。

集群级策略由管理面经 gateway 推送落库（共享企业库或本地 SQLite 镜像）；
本模块在 AgentServer 进程内解析命中策略并归一化，替换原 expert_package
引用链来源。归一化语义（bool 兜底、数值键"无效即未下发"）沿用
``db_queries._normalize_swarmflow``，加载失败由调用方按 fail-closed 处理。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from agent_gateway.enterprise.team.quota_policy import OwnerIdentity
from agent_gateway.enterprise.team.swarmflow_policy import TeamSwarmflowPolicyStore

from jiuwenswarm.common.paths import get_user_workspace_dir
from jiuwenswarm.enterprise.config.effective.db_queries import _normalize_swarmflow


class TeamSwarmflowPolicyService(TeamSwarmflowPolicyStore):
    """进程级 swarmflow 集群策略读取（Gateway 共享库或本地 SQLite）。"""

    @staticmethod
    def _default_sqlite_path() -> Path:
        return get_user_workspace_dir() / "agent" / "teams" / "team_control.db"


_SERVICE: TeamSwarmflowPolicyService | None = None
_SERVICE_LOCK = threading.Lock()


def get_team_swarmflow_policy_service() -> TeamSwarmflowPolicyService:
    global _SERVICE
    if _SERVICE is None:
        with _SERVICE_LOCK:
            if _SERVICE is None:
                _SERVICE = TeamSwarmflowPolicyService()
    return _SERVICE


def set_team_swarmflow_policy_service(service: TeamSwarmflowPolicyService | None) -> None:
    global _SERVICE
    with _SERVICE_LOCK:
        _SERVICE = service


def _resolve_request_identity(request: Any) -> OwnerIdentity:
    """从请求取路由身份；``request=None`` 视为无身份（仅命中无条件策略）。

    ``request_identity`` 抛出的异常原样上抛：身份解析失败时无法判定主体，
    条件门禁可能被跳过，须交由 loader 的 fail-closed 分支关门而非静默降级。

    metadata 未携带 ``user_id`` 时回退 e2a envelope 的独立 ``user_id`` 字段：
    gateway 对 ``config.get`` 等非会话请求不写 routing metadata，身份按协议
    约定承载在 ``envelope.user_id``（gateway 侧声明其为路由/观测唯一权威）。
    缺失该回退时条件策略（如 ``user_id in ('test')``）对代理请求全部判空，
    欢迎页门禁恒 fail-closed（issue #8769）。metadata 里的 user_id 仍优先，
    会话请求的两路身份一致，回退不改变既有语义。
    """
    if request is None:
        return OwnerIdentity()
    from jiuwenswarm.enterprise.team.handlers import request_identity

    identity = request_identity(request)
    if not identity.user_id:
        envelope_user_id = str(getattr(request, "user_id", "") or "").strip()
        if envelope_user_id:
            identity = OwnerIdentity(
                user_id=envelope_user_id,
                group_id=identity.group_id,
                bot_id=identity.bot_id,
            )
    return identity


def _coerce_policy_payload(raw: Any) -> dict[str, Any] | None:
    """命中策略载荷整形：字符串先 JSON 解析；无法得到 dict 时视为读取失败上抛。

    gateway 侧 ``_parse_swarmflow`` 已保证返回 dict 或 None，这里只做深度
    防御——载荷异常若静默返回 None 等价于「未配置策略」而放行门禁（fail-open），
    必须交给 loader 的 fail-closed 分支处理。
    """
    if raw is None:
        return None
    payload = raw
    if isinstance(raw, str):
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"swarmflow policy payload is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(
            f"swarmflow policy payload must be an object, got {type(payload).__name__}"
        )
    return payload


async def resolve_enterprise_swarmflow(request: Any) -> dict[str, Any] | None:
    """集群策略命中 → 归一化 swarmflow dict；未配置任何命中时返回 None。

    共享库读取经 ``run_team_store`` 避免阻塞事件循环（本地 SQLite 直接调用）。
    读取/解析异常直接上抛：loader 侧统一按 ``swarmflow_load_failed`` fail-closed。
    """
    from jiuwenswarm.infrastructure.db.team_store_actor import run_team_store

    identity = _resolve_request_identity(request)
    raw = await run_team_store(
        get_team_swarmflow_policy_service().resolve_swarmflow,
        identity,
    )
    return _normalize_swarmflow(_coerce_policy_payload(raw))


__all__ = (
    "TeamSwarmflowPolicyService",
    "get_team_swarmflow_policy_service",
    "resolve_enterprise_swarmflow",
    "set_team_swarmflow_policy_service",
)
