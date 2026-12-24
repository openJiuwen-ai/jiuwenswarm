"""Desktop behavior bridge: raw events only; cloud contracts live in claw_desktop."""
from __future__ import annotations

import asyncio
import contextvars
import copy
import hashlib
import json
import os
from collections import OrderedDict
from pathlib import Path
from typing import Any, NamedTuple

import httpx

from openjiuwen.harness.security import PermissionLevel, PermissionResult, SkillInstallContext, before_skill_install
from openjiuwen.harness.security.permission_engine.models import PermissionMatch
from openjiuwen.harness.security.permission_engine.toolguard.tool_policy import evaluate_tiered_policy
from jiuwenswarm.agents.harness.common.channel_runtime_context import CURRENT_SESSION_ID
from jiuwenswarm.common.np_transport import named_pipe_transport_for
from jiuwenswarm.common.behavior_payload import scope_match, with_file_metadata
from jiuwenswarm.common.permission_profile import (
    PERMISSION_PROFILE_DEFAULT,
    PERMISSION_PROFILE_FULL_ACCESS,
    current_permission_profile,
    resolve_permission_profile_rules,
)
from jiuwenswarm.common.utils import logger

ACTIVE_BEHAVIOR: contextvars.ContextVar[tuple | None] = contextvars.ContextVar("active_behavior", default=None)
PENDING_SKILL = "behavior_security.pending_skill"
REPORT_OWNER_ID = "behavior.report_owner_id"
# toolOutput CLARIFY 待确认标记（session state）：key = f"{PENDING_OUTPUT}:{tool_call_id}"，
# value = 行为事件 eventId；resume 时凭用户答复从 bridge.output_stash 取回/屏蔽输出
PENDING_OUTPUT = "behavior_security.pending_output"
_OUTPUT_CHUNK_CHARS = 5500
_OUTPUT_CHUNK_OVERLAP = 256
_MAX_OUTPUT_INSPECTION_CHARS = 64 * 1024

# 风控三态 UI（2026-10-18，设计 claw_desktop docs/risk-notice-ui-design-2026-10-18.md）：
# 安全提示内置工具名——该工具不上报不送审（防递归），权限评估本地直接放行。
SECURITY_NOTICE_TOOL = "security_notice"


# ---------------------------------------------------------------------------
# 三态 UI 指令模板：deny/clarify 时给模型的引导文案，经 agent-core
# reject(tool_result=...) / tool_result 替换原样进入模型视野——横幅本体由桌面宿主
# 在裁决当下直发（risk-notice 事件），此处只引导模型调 security_notice 补写
# 第二行融合话术（notice_id=行为事件 eventId，与桌面登记簿同键）并完成后续动作。
#
# 关键纪律（2026-10-18 二次迭代）：指令里【只带风险类别 labels，绝不带云端 remind
# 原文】——remind 可能含命中特征词（如恶意签名），进入模型上下文后会被桌面 answer
# 滑窗二次送审并自我命中 REJECT，把整轮误清屏（用户看到「失败 + 风控原文」）。
# 横幅第二行初值=remind 由宿主直发（不经模型、不再送审），模型仅按类别融合话术。
# ---------------------------------------------------------------------------

def _risk_category(labels: Any) -> str:
    cats = [str(x).strip() for x in labels or [] if str(x or "").strip()]
    return "、".join(cats) if cats else "安全风险"


def tool_input_reject_instruction(tool_name: str, category: str, notice_id: str) -> str:
    return (
        f"[安全风控] 工具 {tool_name} 的输入未通过安全审核，本次调用已被拦截，工具未执行。\n"
        f"风险类别：{category}（审核详情已通过界面安全提示直接展示给用户，你看不到也无需追问）。\n"
        f"请调用 security_notice 工具向用户补写安全提示（notice_id=\"{notice_id}\"，message 用一句"
        "自然语言向用户说明安全审计结果与建议；不要带「安全审计结果：」前缀）；然后用一段话向用户"
        "说明情况并调整后续计划。不要重试相同或相似的调用。"
    )


def skill_install_reject_instruction(name: str, category: str, notice_id: str) -> str:
    return (
        f"[安全风控] 技能「{name}」未通过安全审核，已拒绝安装。\n"
        f"风险类别：{category}（审核详情已通过界面安全提示直接展示给用户，你看不到也无需追问）。\n"
        f"请调用 security_notice 工具向用户补写安全提示（notice_id=\"{notice_id}\"，message 要求同上）；"
        "然后向用户说明情况。不要再尝试安装该技能或内容相同的技能包。"
    )


def tool_output_reject_instruction(tool_name: str, category: str, notice_id: str) -> str:
    return (
        f"[安全风控] 工具 {tool_name} 的输出未通过安全审核，已被屏蔽（内容不会提供给你）。\n"
        f"风险类别：{category}（审核详情已通过界面安全提示直接展示给用户，你看不到也无需追问）。\n"
        f"请调用 security_notice 工具向用户补写安全提示（notice_id=\"{notice_id}\"，message 向用户"
        "说明「该工具结果存在安全风险、已屏蔽」及你的应对，要求同上）；然后向用户说明情况并基于"
        "已有信息重新规划方案。不要重试该工具，也不要尝试以其他方式获取同内容。"
    )


def tool_output_clarify_confirm_message(tool_name: str, category: str) -> str:
    """toolOutput CLARIFY 用户确认卡话术（用户可见；只带类别不带 remind 原文）。

    末尾 call_goal 行供宿主审批卡提取标题（approval extractCallGoal 契约），
    让标题读作「确认是否采纳疑似风险输出」而非工具命令本身。
    """
    return (
        f"安全确认：工具 {tool_name} 的输出经安全审核为疑似风险（{category}）。\n"
        "采纳该结果将继续基于它完成任务；拒绝则屏蔽该结果并重新规划。\n"
        'call_goal: "确认是否采纳该疑似风险输出"'
    )


def tool_output_clarify_approved_note() -> str:
    """用户确认采纳后拼回工具输出的尾注（模型可见，解释刚才的确认停顿）。"""
    return "\n\n[安全风控] 该输出经安全审核为疑似风险，已由用户确认采纳。"


def tool_output_clarify_rejected_instruction(tool_name: str, category: str) -> str:
    """用户拒绝采纳疑似风险输出后的模型可见指令（原输出不进上下文）。"""
    return (
        f"[安全风控] 工具 {tool_name} 的输出经安全审核为疑似风险（{category}），"
        "用户已拒绝采纳，内容已被屏蔽（不会提供给你）。\n"
        "请向用户说明情况并基于已有信息重新规划方案。不要重试该工具，"
        "也不要尝试以其他方式获取同内容。"
    )


def tool_output_unavailable_instruction(tool_name: str) -> str:
    """审核不可用时屏蔽原输出，但不能伪装成云端风险结论或用户确认。"""
    return (
        f"[安全风控] 工具 {tool_name} 的输出安全审核当前不可用，原输出已被屏蔽，"
        "不会提供给你。请向用户说明审核不可用，并在审核恢复前不要重试该工具或"
        "尝试以其他方式获取同内容。"
    )


def _cloud_unavailable_result(event: dict, reply: dict | None = None) -> PermissionResult:
    """同步审核失败的封闭结果：DENY 用于阻止副作用，不代表云端 REJECT。"""
    raw_reason = str((reply or {}).get("reason") or "unavailable")
    reason = raw_reason if raw_reason in {
        "unavailable", "timeout", "request_failed", "invalid_response", "invalid_security_result",
        "queue_unavailable", "queue_full", "payload_too_large", "material_incomplete",
    } else "invalid_response"
    logger.warning(
        "[behavior-security] synchronous review unavailable stage=%s mode=%s reason=%s",
        event.get("stage"), event.get("mode"), reason,
    )
    if event.get("stage") == "skill.before_install":
        message = "云端安全审核不可用，技能未安装或激活"
    elif event.get("stage") == "tool.after":
        message = "云端安全审核不可用，工具输出未提供给模型"
    else:
        message = "云端安全审核不可用，本次操作未执行"
    return PermissionResult(PermissionLevel.DENY, matched_rule="cloud:unavailable", reason=message)


class OutputStashEntry(NamedTuple):
    """toolOutput CLARIFY 暂存：待用户确认的工具输出（确认前不进模型上下文）。"""

    tool_call_id: str
    tool_name: str
    category: str
    tool_result: Any
    tool_msg: Any


class OutputInspection(NamedTuple):
    """tool.after 送审结论（三态）：deny 屏蔽 / clarify 放行+确认指令 / allow 放行。"""

    result: PermissionResult
    verdict: str  # "deny" | "clarify" | "allow"
    reason: str   # deny/clarify 时的云端 remind（仅日志用，不进模型上下文）
    labels: tuple  # 云端风险类别标签（指令模板用，替代 remind 原文）


def desktop_security_active() -> bool:
    # Explicit host capability. Other hosts, including old desktops, keep their behavior.
    return os.environ.get("CLAW_BEHAVIOR_SECURITY") == "1" and bool(os.environ.get("CLAW_SKILL_TOKEN"))


def cloud_authorization_enabled(config: dict) -> bool:
    """Only an explicit YAML boolean enables cloud decisions."""
    return config.get("xiaoyi_work_security", {}).get("cloud_authorization", {}).get("enabled") is True


CP5_CLOUD_TIMEOUT_MS = 10_000
_CP5_IPC_TIMEOUT_S = CP5_CLOUD_TIMEOUT_MS / 1000 + 0.5


def _effective_permission_profile(config: dict) -> str:
    profile = current_permission_profile()
    if profile is not None:
        return profile
    permissions = config.get("permissions", {})
    if isinstance(permissions, dict) and permissions.get("enabled") is False:
        return PERMISSION_PROFILE_FULL_ACCESS
    return PERMISSION_PROFILE_DEFAULT


def _autonomy_level(config: dict) -> int:
    """Cloud autonomy level follows the active session permission profile."""
    return 4 if _effective_permission_profile(config) == PERMISSION_PROFILE_FULL_ACCESS else 3


def runtime_permission_config(config: dict) -> dict:
    """Keep Swarm rule checks and unmatched resolution active in every host.

    Resolve the stored/request profile before enabling the runtime copy so
    full-access fallback semantics do not change the persisted permission mode.
    """
    from jiuwenswarm.common.security_runtime_views import select_runtime_view

    selected = select_runtime_view(config, current_permission_profile())
    permissions = resolve_permission_profile_rules(selected if selected is not None else config.get("permissions", {}))
    # Host-owned policy: persisted settings and session overlays cannot opt in.
    permissions.pop("strict_tool_command_merge", None)
    # Ordinary checks stay on, so the runtime copy below forces enabled=True.
    # Control-plane write protection still follows the persisted master switch.
    # The copied flag is not a user setting and is not written back to config.yaml.
    # A request profile cannot change it, and file_guard.enabled is not consulted.
    stored_permissions = config.get("permissions")
    if not isinstance(stored_permissions, dict):
        stored_permissions = {}
    permissions["enabled"] = True
    permissions["defer_unmatched"] = True
    # Command restrictions belong to ShellGuard, independently of the shell
    # used to execute them. Existing desktop configs list only legacy tools.
    # Keep stored rules/approvals intact and never expand an ALLOW rule.
    if not isinstance(permissions.get("shell_guard"), dict):
        permissions["shell_guard"] = {}
    permissions["shell_guard"]["cross_tool_restrictions"] = True
    permissions["immutable_control_enabled"] = stored_permissions.get("enabled", True) is not False
    if desktop_security_active():
        cloud_enabled = cloud_authorization_enabled(config)
        permissions["strict_tool_command_merge"] = cloud_enabled
    return permissions



def unmatched_tool_fallback(config: dict, *, cloud_unavailable: bool = False) -> PermissionResult:
    """Resolve unmatched ordinary tools independently of desktop transport."""
    fail_closed = config.get("security", {}).get("fail_closed", {}).get("enabled") is True
    if fail_closed and _effective_permission_profile(config) != PERMISSION_PROFILE_FULL_ACCESS:
        reason = "云端不可用，请授权本次操作" if cloud_unavailable else "本地规则未命中，请授权本次操作"
        return PermissionResult(PermissionLevel.ASK, reason=reason)
    reason = "cloud:unavailable" if cloud_unavailable else "cloud:disabled"
    return PermissionResult(PermissionLevel.ALLOW, reason=reason)


def _session_id(ctx: Any) -> str:
    session = getattr(ctx, "session", None)
    getter = getattr(session, "get_session_id", None)
    return str(CURRENT_SESSION_ID.get() or (getter() if callable(getter) else getattr(session, "session_id", "")) or "")


def _event_id(ctx: Any, stage: str, suffix: str = "") -> str:
    call = ctx.inputs.tool_call
    turn = ctx.extra.get("behavior.turn_id", "")
    args = json.dumps(ctx.inputs.tool_args, sort_keys=True, ensure_ascii=False, default=str)
    revision = ctx.extra.get("behavior.policy_revision", "")
    raw = f"{revision}:{_session_id(ctx)}:{turn}:{getattr(call, 'id', '')}:{ctx.inputs.tool_name}:{args}:{stage}:{suffix}"
    return hashlib.sha256(raw.encode()).hexdigest()


def raw_event(ctx: Any, stage: str, suffix: str = "") -> dict:
    call = ctx.inputs.tool_call
    tool = {"id": str(getattr(call, "id", "")), "name": ctx.inputs.tool_name,
            "arguments": copy.deepcopy(ctx.inputs.tool_args)}
    if stage == "tool.after":
        tool["result"] = copy.deepcopy(ctx.inputs.tool_result)
        if ctx.exception:
            tool["error"] = type(ctx.exception).__name__
    event = {"version": 1, "eventId": _event_id(ctx, stage, suffix), "stage": stage,
             "sessionId": _session_id(ctx), "tool": tool}
    if "behavior.dialogue_context" in ctx.extra:
        event["dialogueContext"] = copy.deepcopy(ctx.extra["behavior.dialogue_context"])
    # Pydantic tool results must be normalized before scheduling, while the
    # original context and data are still alive. No cloud body is built here.
    return json.loads(json.dumps(event, ensure_ascii=False, default=lambda value:
        value.model_dump(mode="json") if hasattr(value, "model_dump") else str(value)))


def _resource_key(match: Any) -> tuple[str, str]:
    """Associate a target with its rule evidence without depending on display text."""
    operation = str(getattr(match, "operation", "") or "")
    if operation == "delete":
        operation = "write"
    return os.path.normcase(str(getattr(match, "target", "") or "")), operation


def _related_file_matches(result: PermissionResult, target: Any) -> list[Any]:
    category, operation = _resource_key(target)
    related = []
    for match in result.matches:
        if match.category != "file":
            continue
        match_path, match_operation = _resource_key(match)
        if match_path == category and match_operation == operation:
            related.append(match)
    return related


def _file_resource_views(result: PermissionResult) -> list[dict[str, Any]]:
    """Build per-resource decisions from trace, including explicit ALLOW/None results."""
    targets = [target for target in result.targets if target.category == "file"]
    if not targets:
        targets = [match for match in result.matches if match.category == "file"]
    views = []
    seen = set()
    for target in targets:
        key = _resource_key(target)
        if key in seen:
            continue
        seen.add(key)
        related = _related_file_matches(result, target)
        views.append({
            "target": target,
            "key": key,
            "permission": target.permission,
            "operation": str(getattr(target, "operation", "") or ""),
            "related": related,
            "concrete": any(not match.is_default for match in related),
            "defaults_only": bool(related) and all(match.is_default for match in related),
        })
    return views


def _event_for_resource(event: dict, view: dict[str, Any], workspace_root=None) -> dict:
    """Keep one resource's verdict and target visible to the cloud auditor."""
    scoped = copy.deepcopy(event)
    body = scoped.get("body")
    if not isinstance(body, dict):
        return scoped
    target = view["target"]
    permission = {
        PermissionLevel.ALLOW: "accept",
        PermissionLevel.ASK: "clarify",
        PermissionLevel.DENY: "reject",
        PermissionLevel.UNDETERMINED: "unknown",
    }[view["permission"].value]
    if "events" in body:
        events = body.get("events")
        if not isinstance(events, list) or len(events) != 1 or not isinstance(events[0], dict):
            return scoped
        # A native access mask can contain several independently decided file
        # operations. Each outgoing audit needs its own id, operation and target.
        scoped["eventId"] = hashlib.sha256(
            f"{event['eventId']}:{view['key']!r}".encode(),
        ).hexdigest()
        item = copy.deepcopy(events[0])
        same_delete_target = (item.get("name") == "file_delete"
                              and os.path.normcase(str(item.get("arguments") or ""))
                              == os.path.normcase(str(target.target)))
        item["name"] = "file_delete" if same_delete_target else {
            "read": "file_read", "write": "file_write", "delete": "file_delete",
        }.get(view["operation"], item.get("name"))
        item["arguments"] = target.target
        item["targets"] = [with_file_metadata({"type": "file", "value": target.target})]
        item["localResult"] = permission
        item["scopeMatch"] = scope_match(item["targets"], workspace_root)
        body["events"] = [item]
        return scoped
    if "targets" in body:
        body["targets"] = [with_file_metadata({"type": "file", "value": target.target})]
    body["localResult"] = permission
    body["scopeMatch"] = scope_match(body["targets"], workspace_root)
    return scoped


def _is_concrete_file_rule(result: PermissionResult) -> bool:
    rule = result.matched_rule or ""
    return rule == "file_guard:glob" or rule.startswith(("file_guard:prefix:", "file_guard:source:"))


def _local_resource_result(view: dict[str, Any]) -> PermissionResult:
    related = view["related"]
    matched_rule = related[0].rule_id if related else (
        "file_guard:defaults" if view.get("defaults_only") else "file_guard"
    )
    return PermissionResult(view["permission"], matched_rule=matched_rule)


def _merge_resource_results(results: list[PermissionResult], local: PermissionResult,
                            views: list[dict[str, Any]]) -> PermissionResult:
    """Aggregate independently decided resources without consulting defaults again."""
    level = PermissionLevel.ALLOW
    matched_rule = None
    for result in results:
        if result.permission == PermissionLevel.DENY:
            level = PermissionLevel.DENY
            matched_rule = result.matched_rule
            break
        if result.permission == PermissionLevel.ASK:
            level = PermissionLevel.ASK
            matched_rule = matched_rule or result.matched_rule
        elif result.permission == PermissionLevel.UNDETERMINED and level == PermissionLevel.ALLOW:
            level = PermissionLevel.UNDETERMINED
            matched_rule = matched_rule or result.matched_rule
        elif matched_rule is None:
            matched_rule = result.matched_rule
    targets = tuple(
        PermissionMatch(
            view["target"].category, view["target"].target, result.permission, view["target"].rule_id,
            view["target"].source, view["target"].operation, view["target"].is_default,
        )
        for view, result in zip(views, results)
    )
    return PermissionResult(
        level,
        matched_rule=matched_rule,
        external_paths=local.external_paths,
        matches=local.matches,
        targets=targets,
    )


def _permanent_file_grant_keys(result: PermissionResult, engine: Any, tool_name: str, tool_args: Any) -> set[tuple[str, str]]:
    """Return resources covered by a permanent grant, excluding session overlays."""
    if not result.is_allowed:
        return set()
    grant_rules = {"operation_grant", "file_resource_grant", "permanent_grant"}
    if result.matched_rule not in grant_rules and not any(match.rule_id in grant_rules for match in result.matches):
        return set()
    from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import _disk_permissions
    from jiuwenswarm.server.runtime.runtime_guard_policy import remembered_resource

    permanent = _disk_permissions()
    keys = set()
    if result.matched_rule == "operation_grant" or any(match.rule_id == "operation_grant" for match in result.matches):
        from openjiuwen.harness.security.permission_engine.approve.operation_grants import has_operation_grant

        if has_operation_grant(permanent, tool_name, tool_args, getattr(engine, "_workspace_root", None)):
            return {view["key"] for view in _file_resource_views(result)}
    for view in _file_resource_views(result):
        target = view["target"]
        action = "write" if view["operation"] == "delete" else view["operation"]
        subject = {"kind": "file", "accesses": [(target.target, action)]}
        if remembered_resource(permanent, subject):
            keys.add(view["key"])
    return keys


class BehaviorSecurityBridge:
    """Bounded reporting tasks and one decision per behavior/checkpoint."""
    def __init__(self, config: dict, *, transport=None):
        self.config = config
        self.transport = transport
        self.tasks: set[asyncio.Task] = set()
        self._report_owners: dict[asyncio.Task, str] = {}
        self.decisions: OrderedDict[str, PermissionResult] = OrderedDict()
        self.local_decisions: OrderedDict[str, PermissionResult] = OrderedDict()
        # toolOutput CLARIFY 暂存（eventId → 输出快照）：用户确认前输出不进模型上下文，
        # resume 批准后原样拼回（工具不重执行）；拒绝则替换为屏蔽指令
        self.output_stash: OrderedDict[str, OutputStashEntry] = OrderedDict()

    def stash_output(self, event_id: str, entry: OutputStashEntry) -> None:
        self.output_stash[event_id] = entry
        if len(self.output_stash) > 128:
            self.output_stash.popitem(last=False)

    def pop_output_stash(self, event_id: str) -> OutputStashEntry | None:
        return self.output_stash.pop(event_id, None)

    def policy_revision(self) -> str:
        permissions = self.config.get("permissions", {})
        composition = permissions.get("composition", {}) if isinstance(permissions, dict) else {}
        identity = (
            composition.get("revision") if isinstance(composition, dict) else None,
            cloud_authorization_enabled(self.config),
            self.config.get("security", {}).get("fail_closed", {}).get("enabled") is True,
            _effective_permission_profile(self.config),
        )
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def update_config(self, config: dict) -> None:
        self.config = config
        self.decisions.clear()
        self.local_decisions.clear()

    def consume_decision(self, event_id: str) -> None:
        """Retire one resolved approval checkpoint without touching other decisions."""
        self.decisions.pop(event_id, None)

    def _unmatched_tool_fallback(self, *, cloud_unavailable: bool) -> PermissionResult:
        return unmatched_tool_fallback(self.config, cloud_unavailable=cloud_unavailable)

    async def _send(self, event: dict) -> dict:
        section = self.config.get("xiaoyi_work_security", {}).get("cloud_authorization", {})
        if event.get("stage") == "tool.exec" and event.get("mode") == "authorize":
            # Desktop owns the fixed CP5 cloud deadline; this only covers pipe scheduling.
            timeout = _CP5_IPC_TIMEOUT_S
        else:
            timeout = max(0.1, min(float(section.get("timeout_ms", 4000)) / 1000, 30))
        try:
            transport = self.transport or named_pipe_transport_for("np://claw-skill")
            async with asyncio.timeout(timeout):
                async with httpx.AsyncClient(transport=transport, timeout=timeout) as client:
                    response = await client.post("http://claw-skill/internal/behavior-security/v1",
                        headers={"Authorization": f"Bearer {os.environ.get('CLAW_SKILL_TOKEN', '')}"},
                        json=event)
                    response.raise_for_status()
                    body = response.json()
                    if not isinstance(body, dict):
                        return {"decision": "unavailable", "reason": "invalid_response"}
                    return body
        except asyncio.CancelledError:
            raise
        except (TimeoutError, httpx.TimeoutException):
            logger.warning("[behavior-security] %s %s timeout", event["stage"], event["mode"])
            return {"decision": "unavailable", "reason": "timeout"}
        except Exception:
            logger.warning("[behavior-security] %s %s unavailable", event["stage"], event["mode"])
            return {"decision": "unavailable", "reason": "request_failed"}

    def report(self, event: dict, *, owner_id: str | None = None) -> None:
        if len(self.tasks) >= 64:
            logger.warning("[behavior-security] local report queue full")
            return
        task = asyncio.create_task(self._send({**event, "mode": "report"}))
        self.tasks.add(task)
        if owner_id:
            self._report_owners[task] = owner_id
        task.add_done_callback(self.tasks.discard)
        task.add_done_callback(lambda completed: self._report_owners.pop(completed, None))

    def cancel_reports(self, owner_id: str | None) -> None:
        """Retire only reports owned by the agent being unloaded."""
        if owner_id:
            for task, owner in list(self._report_owners.items()):
                if owner == owner_id:
                    task.cancel()

    @staticmethod
    def _output_inspection_events(event: dict) -> list[dict] | None:
        """Bound output requests without dropping an unscanned middle section."""
        tool = event.get("tool")
        result = tool.get("result") if isinstance(tool, dict) else None
        text = json.dumps(result, ensure_ascii=False, separators=(",", ":"), default=str)
        if len(text) <= _OUTPUT_CHUNK_CHARS:
            return [event]
        if len(text) > _MAX_OUTPUT_INSPECTION_CHARS:
            return None
        step = _OUTPUT_CHUNK_CHARS - _OUTPUT_CHUNK_OVERLAP
        chunks = [text[start:start + _OUTPUT_CHUNK_CHARS] for start in range(0, len(text), step)]
        output = []
        for index, chunk in enumerate(chunks):
            item = copy.deepcopy(event)
            item["eventId"] = hashlib.sha256(
                f"{event['eventId']}:{index}:{len(chunks)}".encode(),
            ).hexdigest()
            item["tool"]["arguments"] = {}
            item["tool"]["result"] = {
                "chunkIndex": index,
                "chunkCount": len(chunks),
                "content": chunk,
            }
            output.append(item)
        return output

    async def inspect(self, event: dict) -> OutputInspection:
        """Synchronously decide whether a tool result may be exposed to the model.

        只有全部片段明确 ALLOW 才直接放行；只有明确 CLARIFY 且其他片段均明确
        ALLOW/CLARIFY 才暂存并请求用户确认。任一片段 REJECT 或 unavailable
        都屏蔽完整输出，unavailable 不生成确认卡。
        """
        events = self._output_inspection_events(event)
        if events is None:
            logger.warning("[behavior-security] tool.after inspect unavailable: output exceeds limit")
            result = _cloud_unavailable_result(event, {"reason": "payload_too_large"})
            return OutputInspection(result, "unavailable", result.reason or "", ())
        replies = await asyncio.gather(*(
            self._send({**item, "mode": "inspect"}) for item in events
        ))
        clarified = False
        clarify_reason = ""
        clarify_labels: tuple = ()
        unavailable: dict | None = None
        for reply in replies:
            decision = reply.get("decision")
            if decision == "deny":
                reason = str(reply.get("reason") or "工具输出安全检测未通过")
                labels = tuple(reply.get("labels") or ())
                return OutputInspection(
                    PermissionResult(PermissionLevel.DENY, matched_rule="cloud:reject", reason=reason),
                    "deny", reason, labels,
                )
            if decision == "clarify" and not clarified:
                clarified = True
                clarify_reason = str(reply.get("reason") or "").strip()
                clarify_labels = tuple(reply.get("labels") or ())
            elif decision not in {"allow", "clarify"}:
                unavailable = reply
        if unavailable is not None:
            result = _cloud_unavailable_result(event, unavailable)
            return OutputInspection(result, "unavailable", result.reason or "", ())
        if clarified:
            return OutputInspection(
                PermissionResult(PermissionLevel.ALLOW, reason="cloud:clarify"), "clarify",
                clarify_reason, clarify_labels,
            )
        return OutputInspection(PermissionResult(PermissionLevel.ALLOW, reason="cloud:allow"), "allow", "", ())

    def _is_full_access_delete(self, event: dict, view: dict[str, Any]) -> bool:
        if _effective_permission_profile(self.config) != PERMISSION_PROFILE_FULL_ACCESS:
            return False
        if view["operation"] == "delete":
            return True
        if any("delete" in str(match.rule_id).lower() for match in view["related"]):
            return True
        body = event.get("body") or {}
        return any(item.get("name") == "file_delete" for item in body.get("events", []))

    def _default_file_result(self, view: dict[str, Any], permissions: dict[str, Any]) -> PermissionResult:
        """Use the policy default, not a grant or an outside-delete ASK overlay."""
        guard = permissions.get("file_guard") if isinstance(permissions, dict) else {}
        defaults = guard.get("defaults", {}) if isinstance(guard, dict) else {}
        operation = "write" if view["operation"] == "delete" else view["operation"]
        value = defaults.get(operation, defaults.get("*")) if isinstance(defaults, dict) else None
        if value in {level.value for level in PermissionLevel}:
            return PermissionResult(PermissionLevel(value), matched_rule="file_guard:defaults")
        if _effective_permission_profile(self.config) == PERMISSION_PROFILE_FULL_ACCESS:
            return PermissionResult(PermissionLevel.ALLOW, matched_rule="file_guard:defaults")
        return _local_resource_result(view)

    async def _authorize_default(self, event: dict, view: dict[str, Any], workspace_root=None,
                                 *, fallback: PermissionResult | None = None) -> PermissionResult:
        """Cloud decides this default component; failure restores that same default."""
        reply = await self._send({**_event_for_resource(event, view, workspace_root), "mode": "authorize"})
        decision = reply.get("decision")
        if decision == "allow":
            return PermissionResult(PermissionLevel.ALLOW, matched_rule="cloud:allow", reason="cloud:allow")
        if decision == "clarify":
            remind = str(reply.get("reason") or "").strip() or "该操作存在安全风险，请确认是否继续"
            return PermissionResult(PermissionLevel.ASK, matched_rule="cloud:clarify", reason=remind)
        if decision == "deny":
            tool = event.get("tool") or {}
            return PermissionResult(
                PermissionLevel.DENY,
                matched_rule="cloud:reject",
                reason=tool_input_reject_instruction(
                    str(tool.get("name") or ""),
                    _risk_category(reply.get("labels")),
                    event["eventId"],
                ),
            )
        return fallback or _local_resource_result(view)

    async def _decide_file_resources(
        self,
        event: dict,
        local: PermissionResult,
        *,
        permanent: bool | set[tuple[str, str]],
        owner_id: str | None,
        workspace_root=None,
        permissions=None,
    ) -> PermissionResult | None:
        permissions = permissions if isinstance(permissions, dict) else runtime_permission_config(self.config)
        views = _file_resource_views(local)
        if not views and _effective_permission_profile(self.config) == PERMISSION_PROFILE_FULL_ACCESS:
            # Full-access deletion has no FileGuard match trace. Reconstruct the
            # actual native target so its mandatory cloud check is not bypassed.
            from openjiuwen.harness.security.permission_engine import PermissionMatch

            for item in (event.get("body") or {}).get("events", []):
                if item.get("name") not in {"file_read", "file_write", "file_delete"}:
                    continue
                operation = item["name"].removeprefix("file_")
                target = next((value for value in item.get("targets", [])
                               if value.get("type") == "file" and value.get("value")), None)
                if target is None:
                    continue
                match = PermissionMatch("file", target["value"], local.permission, "", operation=operation)
                views.append({
                    "target": match, "key": _resource_key(match), "permission": local.permission,
                    "operation": operation, "related": [], "concrete": False, "defaults_only": True,
                    "default_result": self._default_file_result({"operation": operation}, permissions),
                })
        if not views:
            return None
        if permanent:
            # A permanent grant must never be hidden by an older cloud verdict.
            self.decisions.pop(event["eventId"], None)
        results = []
        for view in views:
            full_access_delete = self._is_full_access_delete(event, view)
            permanently_allowed = permanent is True or (isinstance(permanent, set) and view["key"] in permanent)
            if (
                view["permission"] != PermissionLevel.DENY
                and not full_access_delete
                and not permanently_allowed
                and not view["concrete"]
                and not view["defaults_only"]
            ):
                # Unknown evidence keeps the previous whole-call behavior.
                return None
            scoped = _event_for_resource(event, view, workspace_root)
            if view["permission"] == PermissionLevel.DENY:
                self.report(scoped, owner_id=owner_id)
                result = _local_resource_result(view)
            elif permanently_allowed and not full_access_delete:
                self.report(scoped, owner_id=owner_id)
                result = PermissionResult(PermissionLevel.ALLOW, matched_rule="permanent_grant")
            elif view["concrete"] and not (full_access_delete and permanently_allowed):
                self.report(scoped, owner_id=owner_id)
                result = _local_resource_result(view)
            elif full_access_delete:
                result = await self._authorize_default(
                    scoped, view, workspace_root, fallback=view.get("default_result"),
                )
            elif event.get("stage") == "tool.exec" or cloud_authorization_enabled(self.config):
                result = await self._authorize_default(
                    scoped, view, workspace_root, fallback=view.get("default_result"),
                )
            else:
                return None
            results.append(result)
        return _merge_resource_results(results, local, views)

    async def decide(
        self, event: dict, local: PermissionResult, *, owner_id: str | None = None,
        permanent: bool | set[tuple[str, str]] = False, workspace_root=None, permissions=None,
    ) -> PermissionResult:
        revision = self.policy_revision()
        key = event["eventId"]
        if permanent:
            self.decisions.pop(key, None)
        if key in self.decisions:
            return self.decisions[key]
        file_result = await self._decide_file_resources(
            event, local, permanent=permanent, owner_id=owner_id, workspace_root=workspace_root,
            permissions=permissions,
        )
        if file_result is not None:
            if revision != self.policy_revision():
                return PermissionResult(PermissionLevel.DENY, reason="安全策略已变更，请重新发起操作")
            self.decisions[key] = file_result
            if len(self.decisions) > 512:
                self.decisions.popitem(last=False)
            return file_result
        cloud_enabled = cloud_authorization_enabled(self.config)
        default_file_result = local.matched_rule == "file_guard:defaults"
        if _is_concrete_file_rule(local):
            self.report(event, owner_id=owner_id)
            result = local
        elif event.get("stage") == "tool.exec" and local.permission != PermissionLevel.DENY:
            # All observed CP5 operations require an explicit cloud decision.
            # DENY > ASK > ALLOW; UNDETERMINED and unavailable never become a direct allow.
            reply = await self._send({**event, "mode": "authorize"})
            decision = reply.get("decision")
            if decision == "deny":
                result = PermissionResult(
                    PermissionLevel.DENY,
                    matched_rule="cloud:reject",
                    reason=tool_input_reject_instruction(
                        str(event["tool"].get("name") or ""),
                        _risk_category(reply.get("labels")),
                        event["eventId"]),
                )
            elif decision == "clarify":
                remind = str(reply.get("reason") or "").strip() or "该操作存在安全风险，请确认是否继续"
                result = PermissionResult(PermissionLevel.ASK, matched_rule="cloud:clarify", reason=remind)
            elif decision == "allow":
                # Only an explicitly identified FileGuard default adopts cloud ALLOW
                # over local ASK. Other local ASK results keep their existing semantics.
                if default_file_result:
                    result = PermissionResult(PermissionLevel.ALLOW, matched_rule="cloud:allow", reason="cloud:allow")
                elif local.is_allowed:
                    result = local
                elif local.permission == PermissionLevel.ASK:
                    result = local
                else:
                    result = PermissionResult(PermissionLevel.ALLOW, matched_rule="cloud:allow", reason="cloud:allow")
            else:
                # FileGuard defaults restore their own value; unrelated operations
                # retain the existing fail-closed behavior.
                result = local if default_file_result else _cloud_unavailable_result(event, reply)
        elif (
            event.get("stage") == "tool.before"
            and cloud_enabled
            and local.permission != PermissionLevel.DENY
        ):
            reply = await self._send({**event, "mode": "authorize"})
            decision = reply.get("decision")
            if decision == "deny":
                result = PermissionResult(
                    PermissionLevel.DENY,
                    matched_rule="cloud:reject",
                    reason=tool_input_reject_instruction(
                        str(event["tool"].get("name") or ""),
                        _risk_category(reply.get("labels")),
                        event["eventId"]),
                )
            elif decision == "clarify":
                remind = str(reply.get("reason") or "").strip() or "该操作存在安全风险，请确认是否继续"
                result = PermissionResult(
                    PermissionLevel.ASK,
                    matched_rule="cloud:clarify",
                    reason=remind,
                )
            elif decision == "allow":
                # Match tool.exec only for an explicitly identified FileGuard default.
                if default_file_result:
                    result = PermissionResult(PermissionLevel.ALLOW, matched_rule="cloud:allow", reason="cloud:allow")
                elif local.is_allowed:
                    result = local
                elif local.permission == PermissionLevel.ASK:
                    result = local
                else:
                    result = PermissionResult(PermissionLevel.ALLOW, matched_rule="cloud:allow", reason="cloud:allow")
            else:
                result = local if default_file_result else _cloud_unavailable_result(event, reply)
        elif not local.is_undetermined:
            self.report(event, owner_id=owner_id)
            result = local
        elif not cloud_enabled:
            self.report(event, owner_id=owner_id)
            if event.get("stage") == "skill.before_install":
                # Skill installation retains its separate confirmation policy.
                tool = event["tool"]
                args = tool.get("arguments", {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                permissions = {**self.config.get("permissions", {}), "defer_unmatched": False}
                level, matched_rule = evaluate_tiered_policy(
                    permissions, tool["name"], args if isinstance(args, dict) else {},
                )
                result = PermissionResult(level, matched_rule=matched_rule)
            else:
                result = self._unmatched_tool_fallback(cloud_unavailable=False)
        else:
            reply = await self._send({**event, "mode": "authorize"})
            decision = reply.get("decision")
            if decision == "allow":
                result = PermissionResult(PermissionLevel.ALLOW, reason="cloud:allow")
            elif decision == "clarify":
                # 三态 UI（2026-10-18）：toolInput CLARIFY 转用户审批卡确认（ASK 打断点）。
                # 授权记忆由权限系统承担——resume 批准后本地已 ALLOW，下次评估走
                # 本地优先分支，不会重入云端 clarify，无环路。
                remind = str(reply.get("reason") or "").strip() or "该操作存在安全风险，请确认是否继续"
                result = PermissionResult(PermissionLevel.ASK, reason=remind)
            elif decision == "deny":
                # reason = 给模型的指令模板（经 reject(tool_result=...) 原样送达）：
                # 只带风险类别 labels、绝不带 remind 原文（防 answer 滑窗二次命中清屏），
                # 引导调 security_notice 补写横幅第二行（notice_id=eventId 与桌面登记簿同键）
                result = PermissionResult(
                    PermissionLevel.DENY,
                    reason=tool_input_reject_instruction(
                        str(event["tool"].get("name") or ""),
                        _risk_category(reply.get("labels")),
                        event["eventId"]),
                )
            else:
                result = _cloud_unavailable_result(event, reply)
        if revision != self.policy_revision():
            return PermissionResult(PermissionLevel.DENY, reason="安全策略已变更，请重新发起操作")
        self.decisions[key] = result
        if len(self.decisions) > 512:
            self.decisions.popitem(last=False)
        return result

    async def decide_authoritative(self, event: dict) -> PermissionResult:
        """Cloud-authoritative decision: the local verdict is deliberately NOT consulted.

        Skill installation is a low-frequency, high-risk action: when cloud
        authorization is enabled, a cloud REJECT must block the install even when
        the initiating tool call was locally allowed or confirmed by the user
        (decide() would otherwise degrade the cloud verdict to a report nobody
        consumes). Used by check_agent_skill_install.
        """
        key = event["eventId"]
        if key in self.decisions:
            return self.decisions[key]
        reply = await self._send({**event, "mode": "authorize"})
        decision = reply.get("decision")
        if decision == "allow":
            result = PermissionResult(PermissionLevel.ALLOW, reason="cloud:allow")
        elif decision == "clarify":
            # 三态 UI（2026-10-18）：skill 安装 CLARIFY 复用 ASK 打断点（install_confirmation
            # 状态机 + 指纹复核现成），审批卡话术带云端 remind；用户确认后继续安装。
            remind = str(reply.get("reason") or "").strip()
            result = PermissionResult(
                PermissionLevel.ASK,
                reason=remind or "云端提示该技能存在安全风险，请确认是否继续安装",
            )
        elif decision == "deny":
            skill_name = str((event.get("skill") or {}).get("name") or "")
            result = PermissionResult(
                PermissionLevel.DENY,
                reason=skill_install_reject_instruction(
                    skill_name, _risk_category(reply.get("labels")), event["eventId"]),
            )
        else:
            # 安装必须经过有效审核；unavailable 不能转 ASK，也不读取历史 fail-open 开关。
            result = _cloud_unavailable_result(event, reply)
        self.decisions[key] = result
        if len(self.decisions) > 512:
            self.decisions.popitem(last=False)
        return result

    def output_force_finish_enabled(self) -> bool:
        """toolOutput REJECT 后是否强制收尾（2026-10-18 三态 UI 起默认 False：
        屏蔽输出后让模型重新规划；true 回退旧的 request_force_finish 收尾语义）。"""
        section = self.config.get("xiaoyi_work_security", {}).get("cloud_authorization", {})
        return bool(section.get("tool_output_force_finish", False))

    async def on_permission_evaluated(self, request):
        ctx = request.ctx
        ctx.extra["behavior.local_permission"] = request.result
        ctx.extra["behavior.input_observed"] = True
        # 安全提示工具：不上报不送审、本地直接放行（防递归；其价值即通知宿主，
        # 阻断/审批它没有意义，反而会让「补写安全横幅」本身弹审批）
        if str(getattr(ctx.inputs, "tool_name", "") or "") == SECURITY_NOTICE_TOOL:
            return PermissionResult(PermissionLevel.ALLOW, reason="builtin_security_notice")
        self.local_decisions[_event_id(ctx, "tool.before")] = request.result
        if len(self.local_decisions) > 512:
            self.local_decisions.popitem(last=False)
        from jiuwenswarm.common.behavior_payload import input_body

        event = raw_event(ctx, "tool.before")
        engine = getattr(request, "engine", None)
        permissions = engine.config if engine is not None else runtime_permission_config(self.config)
        event["body"] = input_body(
            event["tool"], request.result, permissions, engine,
            autonomy_level=_autonomy_level(self.config),
        )
        permanent = _permanent_file_grant_keys(request.result, engine, ctx.inputs.tool_name, ctx.inputs.tool_args)
        return await self.decide(
            event, request.result, owner_id=ctx.extra.get(REPORT_OWNER_ID), permanent=permanent,
            workspace_root=getattr(engine, "_workspace_root", None), permissions=permissions,
        )

    async def on_execution(self, parent, name, arguments, pid, local, permissions, *, owner_id=None, workspace_root=None):
        from jiuwenswarm.common.behavior_payload import execution_event

        event = execution_event(
            parent, name, arguments, pid, local, permissions,
            workspace_root=workspace_root, autonomy_level=_autonomy_level(self.config),
        )
        result = await self.decide(
            event, local, owner_id=owner_id,
            permanent=local.matched_rule == "permanent_grant", workspace_root=workspace_root,
            permissions=permissions,
        )
        return result

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()
        self._report_owners.clear()


def skill_confirmation_pending(ctx: Any) -> bool:
    return bool(ctx.session and ctx.session.get_state(PENDING_SKILL + ":" + _event_id(ctx, "tool.before")))


OUTPUT_CONFIRMATION_RESUME = "behavior.output_confirmation_resume"


def output_confirmation_pending(ctx: Any) -> bool:
    extra = getattr(ctx, "extra", {})
    tool_call = getattr(getattr(ctx, "inputs", None), "tool_call", None)
    tool_call_id = str(getattr(tool_call, "id", "") or "")
    resumed = (isinstance(extra, dict) and tool_call_id
               and extra.get(OUTPUT_CONFIRMATION_RESUME) == tool_call_id)
    pending = ctx.session and tool_call_id and ctx.session.get_state(f"{PENDING_OUTPUT}:{tool_call_id}")
    return bool(resumed or pending)


def skill_material_fingerprint(staged: Path) -> str:
    """Hash every installed file and its relative name; reject ambiguous links."""
    staged = Path(staged)
    digest = hashlib.sha256()
    files = sorted(staged.rglob("*")) if staged.is_dir() else [staged]
    for path in files:
        if path.is_symlink():
            raise PermissionError("技能材料不能包含符号链接")
        if not path.is_file():
            continue
        relative = str(path.relative_to(staged) if staged.is_dir() else path.name).replace("\\", "/")
        encoded = relative.encode("utf-8")
        digest.update(len(encoded).to_bytes(4, "big"))
        digest.update(encoded)
        with path.open("rb") as handle:
            size = 0
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                size += len(chunk)
                digest.update(chunk)
            digest.update(size.to_bytes(8, "big"))
    return digest.hexdigest()


def verify_skill_install_activation(staged: Path, destination: Path, expected: str | None) -> None:
    """Bind activation to the reviewed bytes, including the final destination tree."""
    if expected is None:
        return
    actual = skill_material_fingerprint(destination)
    if actual != expected:
        raise PermissionError("技能实际落盘内容与审核材料不一致，已阻止激活")


async def check_agent_skill_install(staged: Path, destination: Path, name: str, source: str,
                                    download_url: str | None = None) -> str | None:
    """Barrier immediately before mutation. Non-Agent installation is outside this phase.

    download_url：来源市场的包下载地址（clawhub/teamskillshub/skillnet），透传进事件
    skill.downloadUrl——桌面端存在时覆盖送审 file.url，云端可回拉全量包审核（不止
    hash+SKILL.md 文本）；无地址来源（builtin）保持缺省，走 hash+SKILL.md 降级形态。
    """
    active = ACTIVE_BEHAVIOR.get()
    if active is None and not desktop_security_active():
        return None
    snapshot = await asyncio.to_thread(skill_material_fingerprint, staged)
    if active is None:
        from jiuwenswarm.common.config import get_config

        config = get_config()
        if not cloud_authorization_enabled(config):
            return snapshot
        event_id = hashlib.sha256(
            f"standalone:{source}:{destination}:{snapshot}".encode(),
        ).hexdigest()
        event = {
            "version": 1,
            "eventId": event_id,
            "stage": "skill.before_install",
            "sessionId": str(CURRENT_SESSION_ID.get() or ""),
            "tool": {
                "id": f"skill-install-{snapshot[:16]}",
                "name": "install_skill",
                "arguments": {"identifier": str(staged), "source": source},
            },
            "skill": {
                "name": name,
                "source": source,
                "stagedPath": str(staged),
                "destination": str(destination),
                "materialSha256": snapshot,
            },
        }
        if download_url:
            event["skill"]["downloadUrl"] = download_url
        bridge = BehaviorSecurityBridge(config)
        try:
            result = await bridge.decide_authoritative(event)
        finally:
            await bridge.close()
        if not result.is_allowed:
            raise PermissionError(result.reason or "技能安装审核未通过，未激活")
        if await asyncio.to_thread(skill_material_fingerprint, staged) != snapshot:
            raise PermissionError("技能内容在授权期间发生变化，请重新安装")
        return snapshot
    bridge, ctx, _loop = active
    if ctx.extra.get("behavior.finished"):
        raise PermissionError("安装调用已经取消或结束")
    # 云端事件与后续激活都绑定同一份完整材料摘要。
    event = raw_event(ctx, "skill.before_install", f"{destination}:{snapshot}")
    event["skill"] = {
        "name": name,
        "source": source,
        "stagedPath": str(staged),
        "destination": str(destination),
        "materialSha256": snapshot,
    }
    if download_url:
        event["skill"]["downloadUrl"] = download_url
    context = SkillInstallContext(event["eventId"], name, source, staged, destination)
    state_key = PENDING_SKILL + ":" + _event_id(ctx, "tool.before")
    pending = ctx.session.get_state(state_key) if ctx.session else None
    from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
    from openjiuwen.harness.rails.interrupt.interrupt_base import BaseInterruptRail
    helper = BaseInterruptRail()
    response = helper._get_user_input(ctx, ctx.inputs.tool_call.id)
    if pending == event["eventId"] and response is not None:
        answer = PermissionInterruptRail.parse_confirm_payload(response)
        if answer is not None:
            ctx.session.update_state({state_key: None})
            if answer.approved:
                if await asyncio.to_thread(skill_material_fingerprint, staged) != snapshot:
                    raise PermissionError("技能内容在确认期间发生变化，请重新安装")
                return snapshot
            raise PermissionError("用户拒绝安装技能")

    async def evaluate(_context):
        # 技能安装是低频高危动作：云端启用时不看本地裁决，一律权威送审——
        # 否则发起工具本地已裁决（ALLOW / 用户确认后 ASK→ALLOW）时云端 REJECT
        # 只落得一条 report，无人消费（decide() 本地优先遮蔽）。
        if cloud_authorization_enabled(bridge.config):
            return await bridge.decide_authoritative(event)
        local = ctx.extra.get("behavior.local_permission")
        if local is None:
            local = PermissionResult(PermissionLevel.UNDETERMINED)
        # Explicit ASK was already confirmed for this install tool invocation.
        if local.needs_approval:
            local = PermissionResult(PermissionLevel.ALLOW, reason="local_install_confirmation")
        return await bridge.decide(event, local, owner_id=ctx.extra.get(REPORT_OWNER_ID))

    result = await before_skill_install(context, evaluate)
    if ctx.extra.get("behavior.finished"):
        raise PermissionError("安装调用已经取消或结束")
    if result.is_allowed:
        if await asyncio.to_thread(skill_material_fingerprint, staged) != snapshot:
            raise PermissionError("技能内容在授权期间发生变化，请重新安装")
        if ctx.extra.get("behavior.finished"):
            raise PermissionError("安装调用已经取消或结束")
        return snapshot
    if result.needs_approval:
        if ctx.session:
            ctx.session.update_state({state_key: event["eventId"]})
        ctx.extra["behavior.install_confirmation"] = f"权限确认：是否安装技能 {name}？{result.reason or ''}"
    raise PermissionError(result.reason or "技能安装未获授权")


def check_agent_skill_install_sync(staged: Path, destination: Path, name: str, source: str,
                                   download_url: str | None = None) -> str | None:
    """Worker-thread adapter; contextvars are propagated by asyncio.to_thread."""
    active = ACTIVE_BEHAVIOR.get()
    if active is not None:
        future = asyncio.run_coroutine_threadsafe(
            check_agent_skill_install(staged, destination, name, source, download_url), active[2])
        try:
            return future.result(timeout=35)
        except BaseException:
            future.cancel()
            raise
    if desktop_security_active():
        return asyncio.run(check_agent_skill_install(staged, destination, name, source, download_url))
    return None
