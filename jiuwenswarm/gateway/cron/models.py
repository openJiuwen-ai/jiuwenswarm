from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone as dt_timezone
from enum import Enum
from typing import Any

from jiuwenswarm.common.work_mode import (
    DEFAULT_WEB_WORK_MODE,
    normalize_work_mode,
)
from jiuwenswarm.edition import is_enterprise
from jiuwenswarm.gateway.cron.cron_expr import validate_cron_expression


class CronTargetChannel(str, Enum):
    """推送频道枚举。"""

    WEB = "web"
    TUI = "tui"
    FEISHU = "feishu"
    WHATSAPP = "whatsapp"
    WECOM = "wecom"
    XIAOYI = "xiaoyi"
    WECHAT = "wechat"
    DINGTALK = "dingtalk"


def _feishu_enterprise_app_id(s: str) -> str:
    """feishu_enterprise 通道键仅为 feishu_enterprise:<app_id>；忽略 :chat: 等后续后缀。"""
    parts = str(s or "").strip().split(":")
    if len(parts) < 2 or parts[0].strip().lower() != "feishu_enterprise":
        return ""
    return parts[1].strip()


def is_valid_target_channel_id(raw: str) -> bool:
    s = str(raw or "").strip()
    if not s:
        return False
    if s.startswith("feishu_enterprise:"):
        return bool(_feishu_enterprise_app_id(s))
    try:
        CronTargetChannel(s.lower())
        return True
    except ValueError:
        return False


def normalize_target_channel_id(raw: str, *, default: str = CronTargetChannel.WEB.value) -> str:
    s = str(raw or "").strip()
    if not s:
        return default
    if s.startswith("feishu_enterprise:"):
        app_id = _feishu_enterprise_app_id(s)
        if app_id:
            return f"feishu_enterprise:{app_id}"
        return default
    low = s.lower()
    try:
        return CronTargetChannel(low).value
    except ValueError:
        return default


def _normalize_targets_str(raw: str) -> str:
    """将 targets 字符串规范为 CronTargetChannel 枚举值，非法则默认 web。"""
    return normalize_target_channel_id(raw, default=CronTargetChannel.WEB.value)


# Cron job execution modes (passed to AgentServer as chat.send params["mode"]).
CRON_JOB_MODES: frozenset[str] = frozenset(
    {
        "agent",       # 合并后的单一 agent 模式
        "plan",        # legacy shorthand（归一到 agent）
        "team",        # multi-agent team mode
        "agent.plan",  # legacy（归一到 agent）
        "agent.fast",  # legacy（归一到 agent）
        "team.plan",
        "code.team",
        # 不走 chat.send，scheduler 消费时直接发 PROACTIVE_TICK WS 请求
        # 触发 AgentServer ProactiveEngine.tick_now()。由 proactive_cron_sync 自动注册。
        "proactive.tick",
    }
)


# Canonical default when create/update/runtime do not specify mode.
CRON_JOB_DEFAULT_MODE: str = "agent"

# 集群(team)模式相关的 cron 执行模式；企业版不开集群模式定时器，创建/更新时直接拒绝。
_TEAM_CRON_MODES: frozenset[str] = frozenset({"team", "team.plan", "code.team"})

# 名称/描述最大长度（前后端保持一致，见 CronTaskDrawer.tsx 同名常量）。
# 名称对齐 ConfigPanel 里 Agent 名称字段的 64；描述对齐产品确认的 500。
CRON_JOB_NAME_MAX_LENGTH: int = 64
CRON_JOB_DESCRIPTION_MAX_LENGTH: int = 500

_CRON_JOB_MODE_ALIASES: dict[str, str] = {
    "plan": "agent",
    "agent.plan": "agent",
    "agent.fast": "agent",
}


def validate_cron_job_payload(
    data: dict[str, Any],
    *,
    strict_mode: bool = False,
) -> None:
    """Validate cron job field constraints shared by deserialize and create/update.

    Does not mutate ``data``. Raises ``ValueError`` on violation.

    * ``strict_mode=False`` (``CronJob.from_dict``, Agent update merged preflight):
      field hard-rules only; ``mode`` stays lenient so legacy rows with unknown
      modes can still load / be renamed via coerce. Patch ``mode`` is still
      strictly checked separately when present on update.
    * ``strict_mode=True`` (Agent create preflight): also reject invalid ``mode``
      via ``normalize_cron_job_mode`` (aligned with create APIs).
    """
    # Align with build_new_cron_job: missing/None → 0 (not "must be int").
    wake_offset_seconds_raw = data.get("wake_offset_seconds", 0)
    if wake_offset_seconds_raw is None:
        wake_offset_seconds_raw = 0
    try:
        int(wake_offset_seconds_raw)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("wake_offset_seconds must be int") from exc

    description = str(data.get("description") or "").strip()
    if not description:
        raise ValueError("description is required")
    if len(description) > CRON_JOB_DESCRIPTION_MAX_LENGTH:
        raise ValueError(
            f"description must be at most {CRON_JOB_DESCRIPTION_MAX_LENGTH} characters"
        )

    targets_raw = data.get("targets", "")
    targets_str = ""
    if isinstance(targets_raw, str):
        targets_str = targets_raw.strip()
    elif isinstance(targets_raw, list):
        for item in targets_raw:
            if isinstance(item, dict):
                ch = str(item.get("channel_id") or "").strip()
                if ch:
                    targets_str = ch
                    break

    job_id = str(data.get("id") or "").strip()
    name = str(data.get("name") or "").strip()
    cron_expr = str(data.get("cron_expr") or "").strip()
    timezone = str(data.get("timezone") or "").strip()

    if not job_id:
        raise ValueError("id is required")
    if not name:
        raise ValueError("name is required")
    if len(name) > CRON_JOB_NAME_MAX_LENGTH:
        raise ValueError(f"name must be at most {CRON_JOB_NAME_MAX_LENGTH} characters")
    if not cron_expr:
        raise ValueError("cron_expr is required")
    if not timezone:
        raise ValueError("timezone is required")
    validate_cron_expression(cron_expr, timezone=timezone)
    if not targets_str:
        raise ValueError("targets is required")

    timeout_seconds_raw = data.get("timeout_seconds", None)
    if timeout_seconds_raw is not None:
        normalize_cron_job_timeout_seconds(timeout_seconds_raw)

    if strict_mode:
        mode_raw = data.get("mode", None)
        if mode_raw is not None and str(mode_raw).strip():
            normalize_cron_job_mode(mode_raw)


def normalize_cron_job_mode(raw: Any, *, default: str = CRON_JOB_DEFAULT_MODE) -> str:
    """Normalize and validate a cron job execution mode (strict, for create/update APIs).

    legacy 别名（plan / agent.plan / agent.fast）在此处即归一为 "agent" 后落库，
    而非仅依赖运行时（AgentServer 侧）兜底归一。

    企业版不支持集群(team)模式定时器：create/update 传入 team 类 mode 时直接抛
    ValueError（参数非法，创建/更新失败），不做任何兜底归一。
    """
    if raw is None:
        return default
    value = str(raw).strip().lower()
    if not value:
        return default
    if is_enterprise() and value in _TEAM_CRON_MODES:
        raise ValueError(
            f"Cluster (team) cron mode {raw!r} is not supported in the enterprise edition. "
            f"Valid: {', '.join(cron_job_modes_for_tools())}"
        )
    if value not in CRON_JOB_MODES:
        raise ValueError(
            f"Invalid cron job mode {raw!r}. "
            f"Valid: {', '.join(sorted(CRON_JOB_MODES))}"
        )
    return _CRON_JOB_MODE_ALIASES.get(value, value)


def coerce_cron_job_mode(raw: Any, *, default: str = CRON_JOB_DEFAULT_MODE) -> str:
    """Normalize mode for runtime/persistence; unknown values pass through lowercased."""
    if raw is None:
        return default
    value = str(raw).strip().lower()
    if not value:
        return default
    return _CRON_JOB_MODE_ALIASES.get(value, value)


def cron_job_modes_for_tools() -> list[str]:
    modes = sorted(CRON_JOB_MODES)
    if is_enterprise():
        # 企业版不开集群(team)模式定时器，工具 schema / cron.job.meta 都不暴露 team 类 mode。
        modes = [m for m in modes if m not in _TEAM_CRON_MODES]
    return modes


def cron_job_metadata() -> dict[str, str | list[str] | int]:
    """Cron job schema for clients (TUI/Web); single source for supported modes."""
    return {
        "modes": cron_job_modes_for_tools(),
        "default_mode": CRON_JOB_DEFAULT_MODE,
        "default_timeout_seconds": CRON_DEFAULT_TIMEOUT_SECONDS,
        "default_team_timeout_seconds": CRON_TEAM_DEFAULT_TIMEOUT_SECONDS,
        "max_timeout_seconds": CRON_MAX_TIMEOUT_SECONDS,
    }


CRON_DEFAULT_TIMEOUT_SECONDS: int = 10 * 60
CRON_TEAM_DEFAULT_TIMEOUT_SECONDS: int = 20 * 60
CRON_MAX_TIMEOUT_SECONDS: int = 72 * 60 * 60
# Backward-compatible alias used by older imports/tests.
CRON_TEAM_STREAM_TIMEOUT_SECONDS: float = float(CRON_TEAM_DEFAULT_TIMEOUT_SECONDS)


def normalize_cron_job_timeout_seconds(raw: Any) -> int | None:
    """Validate optional per-job timeout override (seconds)."""
    if raw is None:
        return None
    try:
        value = int(raw)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("timeout_seconds must be int") from exc
    if value < 60:
        raise ValueError("timeout_seconds must be at least 60")
    if value > CRON_MAX_TIMEOUT_SECONDS:
        raise ValueError(f"timeout_seconds must be at most {CRON_MAX_TIMEOUT_SECONDS}")
    return value


def validate_cron_model(raw: Any) -> str | None:
    """Validate model name/alias against configured models. Returns canonical model_name or raises.

    If the input is an alias, resolves to the underlying ``model_client_config.model_name``
    so the stored value is always a key AgentServer ``_model_cache`` can look up.
    """
    if raw is None:
        return None
    value = str(raw).strip()
    if not value:
        return None
    from jiuwenswarm.common.config import get_model_config, get_model_names

    entry = get_model_config(value)
    if entry is not None:
        mcc = entry.get("model_client_config") or {}
        canonical = (mcc.get("model_name") or "").strip()
        return canonical if canonical else value
    available = get_model_names()
    hint = ", ".join(available[:20]) if available else "(no models configured)"
    if len(available) > 20:
        hint += f" ... and {len(available) - 20} more"
    raise ValueError(
        f"Unknown model {value!r}. Available models: {hint}"
    )


def resolve_cron_job_timeout_seconds(job: "CronJob") -> float:
    """Return effective execution timeout for a cron job."""
    raw = getattr(job, "timeout_seconds", None)
    if raw is not None:
        return float(int(raw))
    if is_team_cron_mode(job.mode):
        return float(CRON_TEAM_DEFAULT_TIMEOUT_SECONDS)
    return float(CRON_DEFAULT_TIMEOUT_SECONDS)


def is_team_cron_mode(mode: str | None) -> bool:
    """Return True when a cron job should run via Team + SwarmFlow streaming."""
    value = str(mode or "").strip().lower()
    return value in _TEAM_CRON_MODES


@dataclass(frozen=True)
class CronTarget:
    """Where to push cron results."""

    channel_id: str
    session_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel_id": self.channel_id,
            "session_id": self.session_id,
        }

    @staticmethod
    def from_dict(data: dict[str, Any]) -> "CronTarget":
        channel_id = str(data.get("channel_id") or "").strip()
        session_id_raw = data.get("session_id", None)
        session_id = str(session_id_raw).strip() if isinstance(session_id_raw, str) else None
        if not channel_id:
            raise ValueError("target.channel_id is required")
        return CronTarget(channel_id=channel_id, session_id=session_id or None)


@dataclass
class CronJob:
    """Cron job persisted in cron_jobs.json."""

    id: str
    name: str
    enabled: bool
    cron_expr: str
    timezone: str
    wake_offset_seconds: int = 0
    description: str = ""
    # For one-shot schedules where croniter has no "next" after the run.
    expired: bool = False
    # Target channel ID to push results to (e.g. "web").
    # JSON 字段名仍然叫 targets，用字符串保存频道 ID，兼容旧数据。
    targets: str = ""
    # SessionMap 形态（如 feishu::chat_id::bot_id::...），仅 feishu_enterprise 投递用；由 AgentServer 上下文写入。
    session_id: str | None = None
    created_at: float | None = None
    updated_at: float | None = None
    # 企业库调度权威：下一趟 push 时刻（epoch 秒，UTC 语义由 timezone 解释）
    next_run_at: float | None = None
    last_run_at: float | None = None
    # 记录定时任务是在群聊("group")还是私聊("p2p")中创建的，用于推送时决定是否走 IMOutboundPipeline
    chat_type: str | None = None
    # 定时任务执行时使用的 Agent 模式；未指定时默认 agent（plan/fast 已合并）
    mode: str = CRON_JOB_DEFAULT_MODE
    # 执行一次后自动删除（用于提醒类任务）
    delete_after_run: bool = False
    # 单次执行超时（秒）；未配置时普通模式 10 分钟，team 模式 20 分钟
    timeout_seconds: int | None = None
    # 归属项目 ID；由创建时 project_dir 匹配获得，匹配不到可见项目为空串（默认项目）
    project_id: str = ""
    # 最近一次执行产生的会话 ID；调度器在创建执行会话后回写，未执行过为 None
    last_session_id: str | None = None
    # 执行时使用的模型；None 表示使用 AgentServer 默认模型
    model_name: str | None = None
    # 飞书多应用场景：创建该定时任务的 app_id，用于推送时定位到正确的 app 配置
    app_id: str = ""
    # 企业路由身份（与 targets / SessionMap 语义独立；空值兼容非企业旧任务）
    group_id: str | None = None
    bot_id: str | None = None
    user_id: str | None = None
    # 工作模式派生快照：由 project_id 归属推导（"code" / "work"）。
    # 不作为独立隔离维度，任务归属仍以 project_id 为准。
    # from_dict 仅做 normalize + 兜底 "work"，不做跨层 Project 反查；
    # 精确值由创建/更新路径从 Project 记录注入，或由展示层二次查询覆盖。
    work_mode: str = DEFAULT_WEB_WORK_MODE
    # Multi-tenant scope (Gateway CronTenantRegistry / Agent CronTools).
    service_id: str = "default"
    agent_id: str = "default"

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "enabled": bool(self.enabled),
            "expired": bool(self.expired),
            "cron_expr": self.cron_expr,
            "timezone": self.timezone,
            "wake_offset_seconds": int(self.wake_offset_seconds),
            "description": self.description,
            "targets": self.targets,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "next_run_at": self.next_run_at,
            "last_run_at": self.last_run_at,
            "service_id": self.service_id,
            "agent_id": self.agent_id,
        }
        if self.session_id:
            d["session_id"] = self.session_id
        if self.chat_type:
            d["chat_type"] = self.chat_type
        if self.mode:
            d["mode"] = self.mode
        if self.delete_after_run:
            d["delete_after_run"] = bool(self.delete_after_run)
        if self.timeout_seconds is not None:
            d["timeout_seconds"] = int(self.timeout_seconds)
        # project_id 始终输出（空串表示默认项目，与 SessionInfo.project_id 语义一致）
        d["project_id"] = self.project_id or ""
        # work_mode 始终输出（派生快照字段，由 project_id 归属推导，与 project_id 一致）
        d["work_mode"] = self.work_mode or DEFAULT_WEB_WORK_MODE
        # last_session_id 仅在非空时输出（与 session_id/chat_type 可选字段策略一致）
        if self.last_session_id:
            d["last_session_id"] = self.last_session_id
        if self.model_name:
            d["model_name"] = self.model_name
        if self.app_id:
            d["app_id"] = self.app_id
        if self.group_id:
            d["group_id"] = self.group_id
        if self.bot_id:
            d["bot_id"] = self.bot_id
        if self.user_id:
            d["user_id"] = self.user_id
        return d

    @staticmethod
    def from_dict(data: dict[str, Any]) -> "CronJob":
        # Shared field hard-rules (lenient mode: do not reject unknown legacy modes).
        validate_cron_job_payload(data, strict_mode=False)

        job_id = str(data.get("id") or "").strip()
        name = str(data.get("name") or "").strip()
        cron_expr = str(data.get("cron_expr") or "").strip()
        timezone = str(data.get("timezone") or "").strip()
        enabled = bool(data.get("enabled", False))
        expired = bool(data.get("expired", False))

        wake_offset_seconds_raw = data.get("wake_offset_seconds", 0)
        if wake_offset_seconds_raw is None:
            wake_offset_seconds_raw = 0
        wake_offset_seconds = int(wake_offset_seconds_raw)
        if wake_offset_seconds < 0:
            wake_offset_seconds = 0

        description = str(data.get("description") or "").strip()

        # targets 新格式是字符串；旧格式是 list[dict]，此处做兼容。
        targets_raw = data.get("targets", "")
        targets_str = ""
        if isinstance(targets_raw, str):
            targets_str = targets_raw.strip()
        elif isinstance(targets_raw, list):
            # legacy: list of {channel_id, session_id?}
            for item in targets_raw:
                if isinstance(item, dict):
                    ch = str(item.get("channel_id") or "").strip()
                    if ch:
                        targets_str = ch
                        break

        created_at = data.get("created_at", None)
        updated_at = data.get("updated_at", None)
        created_at_f = float(created_at) if isinstance(created_at, (int, float)) else None
        updated_at_f = float(updated_at) if isinstance(updated_at, (int, float)) else None

        def _epoch_field(key: str) -> float | None:
            val = data.get(key, None)
            if isinstance(val, (int, float)):
                return float(val)
            if isinstance(val, str) and val.strip():
                try:
                    parsed = datetime.fromisoformat(val.replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=dt_timezone.utc)
                    return float(parsed.timestamp())
                except ValueError:
                    return None
            return None

        next_run_at_f = _epoch_field("next_run_at")
        last_run_at_f = _epoch_field("last_run_at")

        targets_str = _normalize_targets_str(targets_str)

        sid_raw = data.get("session_id", None)
        job_session_id = str(sid_raw).strip() if isinstance(sid_raw, str) and str(sid_raw).strip() else None

        chat_type_raw = data.get("chat_type", None)
        job_chat_type = (
            str(chat_type_raw).strip()
            if isinstance(chat_type_raw, str) and str(chat_type_raw).strip()
            else None
        )

        mode_raw = data.get("mode", None)
        if isinstance(mode_raw, str) and str(mode_raw).strip():
            job_mode = coerce_cron_job_mode(mode_raw)
        else:
            job_mode = CRON_JOB_DEFAULT_MODE

        delete_after_run = bool(data.get("delete_after_run", False))

        timeout_seconds_raw = data.get("timeout_seconds", None)
        timeout_seconds = None
        if timeout_seconds_raw is not None:
            timeout_seconds = normalize_cron_job_timeout_seconds(timeout_seconds_raw)

        # project_id / last_session_id：老数据兜底（无 project_id → ""，无 last_session_id → None）
        project_id_raw = data.get("project_id", "")
        project_id = str(project_id_raw).strip() if isinstance(project_id_raw, str) else ""
        last_session_id_raw = data.get("last_session_id", None)
        last_session_id = (
            str(last_session_id_raw).strip()
            if isinstance(last_session_id_raw, str) and str(last_session_id_raw).strip()
            else None
        )

        model_raw = data.get("model_name", None)
        job_model_name = str(model_raw).strip() if isinstance(model_raw, str) and str(model_raw).strip() else None
        app_id_raw = data.get("app_id", "")
        job_app_id = str(app_id_raw).strip() if isinstance(app_id_raw, str) else ""

        # work_mode：仅做 normalize + 兜底 "work"，不做跨层 Project 反查
        # （gateway.cron.models 是底层数据模型，不应反向依赖 server.runtime.session.project_store）
        # 精确值由创建/更新路径从 Project 记录注入，或由展示层二次查询覆盖。
        job_work_mode = normalize_work_mode(data.get("work_mode"), default=DEFAULT_WEB_WORK_MODE)
        job_service_id = str(data.get("service_id") or "default").strip() or "default"
        job_agent_id = str(data.get("agent_id") or "default").strip() or "default"

        def _opt_id(key: str) -> str | None:
            raw = data.get(key, None)
            return str(raw).strip() if isinstance(raw, str) and str(raw).strip() else None

        return CronJob(
            id=job_id,
            name=name,
            enabled=enabled,
            expired=expired,
            cron_expr=cron_expr,
            timezone=timezone,
            wake_offset_seconds=wake_offset_seconds,
            description=description,
            targets=targets_str,
            session_id=job_session_id,
            created_at=created_at_f,
            updated_at=updated_at_f,
            next_run_at=next_run_at_f,
            last_run_at=last_run_at_f,
            chat_type=job_chat_type,
            mode=job_mode,
            delete_after_run=delete_after_run,
            timeout_seconds=timeout_seconds,
            project_id=project_id,
            last_session_id=last_session_id,
            model_name=job_model_name,
            app_id=job_app_id,
            work_mode=job_work_mode,
            group_id=_opt_id("group_id"),
            bot_id=_opt_id("bot_id"),
            user_id=_opt_id("user_id"),
            service_id=job_service_id,
            agent_id=job_agent_id,
        )


@dataclass
class CronRunState:
    """In-memory state for a single scheduled run (not persisted)."""

    run_id: str
    job_id: str
    wake_at_iso: str
    push_at_iso: str
    status: str = "pending"  # pending|running|succeeded|failed
    placeholder_sent: bool = False
    pushed_final: bool = False
    started_at: float | None = None
    finished_at: float | None = None
    result_text: str | None = None
    error: str | None = None
    job_name: str | None = None
    targets: str | None = None
    session_id: str | None = None
    chat_type: str | None = None
    timezone: str | None = None
    exec_channel_id: str | None = None
    exec_session_id: str | None = None
    # ``cron.job.run_now`` 预分配 run 时使用当前时刻，与库表 ``next_run_at`` 不一致，
    # 不能走条件 UPDATE 认领（否则会静默跳过 wake）。
    manual_trigger: bool = False
    # run_now 提前创建了真实执行会话（非 team 模式），_on_wake 复用而不再重复创建。
    session_preallocated: bool = False
    # 本趟运行中 chat.file 帧携带的产物文件项，终态时固化进运行历史表。
    file_items: list = field(default_factory=list)
