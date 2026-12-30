# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""产物交付判定的纯函数，供 TurnFinalizerRail 与 Flash 交付守卫共用。

- 版本指纹与候选集：候选 = 本回合产物登记 − 推送回执（路径 + 版本指纹）。
- 交付判定：一次轻量模型调用，只回答「哪些文件该交付、是否豁免」，不再混待办判定。
- 未交付清单：模型被提醒后仍未补发时系统不代发，改以 ``chat.system_notice`` 如实提示。

本模块不持有任何回合状态，也不写流。
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass, field
from typing import Any

from jiuwenswarm.common.utils import logger

# 回合级 extra 里的交付事实（交付守卫写入，终态汇总读取）。
DELIVERY_SUMMARY_EXTRA_KEY = "_artifact_delivery_summary"
# 交付守卫的合成提醒：tool_call id 前缀。命中即不执行真实发送，只回一条提醒。
DELIVERY_NUDGE_ID_PREFIX = "artifact-delivery-nudge-"
DELIVERY_NUDGE_TOOL_NAME = "send_file_to_user"

# 判定失败、文件已不存在等情况一律不催办；这里只区分清单上的原因。
REASON_NOT_ATTEMPTED = "not_attempted"
REASON_SEND_FAILED = "send_failed"
REASON_VERSION_UPDATED = "version_updated"
REASON_LABELS = {
    REASON_NOT_ATTEMPTED: "未尝试发送",
    REASON_SEND_FAILED: "发送失败",
    REASON_VERSION_UPDATED: "已更新版本、未重新发送",
}

_SKIP_REASONS = ("asking_confirmation", "draft", "local_only", "not_final", "none")
_REPLY_TEXT_MAX_CHARS = 4000
# 推理模型（如 GLM-5.3）的 reasoning 也计入 max_tokens；1024 会在正文前被截断，
# 导致判定失败降级。留出 reasoning + JSON 的双份额度。
DELIVERY_CHECK_MAX_TOKENS = 2048
# 整次判定调用的总上限。首包 / 空闲超时只约束相邻分片，流持续吐分片时没有上界；
# 收尾判定卡住会拖住正文放出，两次判定（交付 + 待办收口）各卡满一次仍须低于
# 回合看门狗（默认 600s）。
DELIVERY_CHECK_TOTAL_BUDGET_SECONDS = 120.0
# 只对这些「始终思考」族下发生思考档位：其它模型（gpt-4o 等）收到 reasoning_effort
# 会被 OpenAI 兼容端点以 400 拒绝，判定调用会恒降级为「未交付」。
_ALWAYS_ON_REASONING_STYLES = frozenset({"glm53_reasoning_effort", "effort_only"})


def is_delivery_nudge(tool_call: Any) -> bool:
    """True when this call is the delivery guard's synthetic reminder, not a real send."""
    tool_call_id = str(getattr(tool_call, "id", "") or "")
    return tool_call_id.startswith(DELIVERY_NUDGE_ID_PREFIX)


def path_key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def file_version(path: str) -> tuple[int, int] | None:
    """文件版本指纹 ``(size, mtime_ns)``；文件不存在或不可读时返回 None。"""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns


@dataclass(frozen=True)
class DeliveryCheck:
    """一次交付判定的结构化输出（只做交付判定，不含待办）。"""

    deliver: list[str] = field(default_factory=list)
    skip_reason: str = "none"
    missing: list[str] = field(default_factory=list)

    @property
    def exempt(self) -> bool:
        """``skip_reason`` 非空即豁免：不催办、不追加未交付清单。"""
        return self.skip_reason != "none"

    def wanted(self, candidates: list[str]) -> list[str]:
        """应交付但尚未送达的路径：``deliver`` ∪ ``missing``，且只认候选集内的路径。"""
        allowed = set(candidates)
        return list(dict.fromkeys(
            path for path in (*self.deliver, *self.missing) if path in allowed
        ))


def partition_by_receipt(
    registered: list[str],
    receipts: dict[str, tuple[int, int]],
    postprocess: dict[str, tuple[tuple[int, int], tuple[int, int]]] | None = None,
) -> tuple[list[str], list[str]]:
    """登记表按回执拆分：返回 (未交付, 已更新版本未重发)。

    没有回执的路径是未交付候选；有回执但当前版本指纹与回执不一致的路径是
    「先发后改」，不触发补发循环，只进未交付清单（§3.7）。回执指纹不再改写。
    ``postprocess`` 记录「发送版本 → 后处理版本」：当前版本指纹与之吻合的路径
    是发送后由水印等后处理改写的，已送达，两边都不进。
    """
    missing: list[str] = []
    outdated: list[str] = []
    for path in dict.fromkeys(registered):
        receipt = receipts.get(path_key(path))
        if receipt is None:
            missing.append(path)
            continue
        current = file_version(path)
        if current == receipt:
            continue
        if postprocess and postprocess.get(path_key(path)) == (receipt, current):
            continue
        outdated.append(path)
    return missing, outdated


def send_request_args(tool_args: Any) -> dict:
    """路径和目标须来自同一次解析，兼容工具回调的 JSON 字符串入参。"""
    if isinstance(tool_args, str):
        try:
            tool_args = json.loads(tool_args)
        except ValueError:
            return {}
    return tool_args if isinstance(tool_args, dict) else {}


def send_request_paths(tool_args: Any) -> list[str]:
    """从 send_file_to_user 入参里取出文件路径。"""
    raw = send_request_args(tool_args).get("abs_file_path_list")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


DELIVERY_CHECK_SYSTEM_PROMPT = (
    "你是文件交付核对器。根据给定的证据，判断本轮生成的候选文件是否需要发送给用户。\n"
    "只输出一个 JSON 对象，不要输出任何其他文字（包括思考过程或解释）。格式：\n"
    '{"deliver": ["<path>"], "skip_reason": "asking_confirmation|draft|local_only|not_final|none",'
    ' "missing": ["<path>"]}\n'
    "判定规则：\n"
    "1. deliver 只能从 candidates 中选路径：用户本轮明确要求、或作为最终成果应当发送的文件；"
    "中间产物、过程文件、用户没有要求的文件不选。无法判断时输出空数组。\n"
    "2. missing 是 deliver 中从工具轨迹看尚未成功发送给用户的路径；已成功发送的不列入。\n"
    "3. skip_reason：本轮明确不应催促发送时填写——reply_text 正在征询用户是否发送"
    "（asking_confirmation）、文件是待确认的草稿（draft）、用户只要求本地保存（local_only）、"
    "文件仍是未完成的中间版本（not_final）；否则为 none。local_only / draft 仅在用户明确要求"
    "全部产物都不发送时使用；混合请求（部分发送、部分本地保存）填 none，未要求发送的文件"
    "不选入 deliver。\n"
)


def delivery_check_user_prompt(
    user_request: str, candidates: list[str], reply_text: str, tool_trajectory: list[dict[str, Any]]
) -> str:
    entries: list[dict[str, Any]] = []
    for order, path in enumerate(candidates):
        try:
            size: int | None = os.path.getsize(path)
        except OSError:
            size = None
        entries.append({"path": path, "type": os.path.splitext(path)[1].lower(), "size": size, "order": order})
    payload = {
        "user_request": (user_request or "")[:_REPLY_TEXT_MAX_CHARS],
        "candidates": entries,
        "tool_trajectory": tool_trajectory,
        "reply_text": (reply_text or "")[-_REPLY_TEXT_MAX_CHARS:],
    }
    return json.dumps(payload, ensure_ascii=False, default=str)


def parse_delivery_check(raw: str, candidates: list[str], *, strict: bool = False) -> DeliveryCheck | None:
    """解析判定输出；结构非法返回 None（调用方按「未交付且不催办」处理）。"""
    from jiuwenswarm.server.runtime.skill_turbo.json_utils import extract_llm_json

    try:
        data = extract_llm_json(raw)
    except Exception:  # noqa: BLE001 - 输出非法按判定失败处理
        return None
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("deliver", []), list) or not isinstance(data.get("missing", []), list):
        return None
    raw_reason = data.get("skip_reason")
    reason = raw_reason.strip().lower() if isinstance(raw_reason, str) else ""
    if strict and reason not in _SKIP_REASONS:
        # Automatic sends require an explicit decision. Unknown or absent reasons
        # must never be treated as permission to send.
        return DeliveryCheck(skip_reason="not_final")
    allowed = set(candidates)

    def _paths(items: Any) -> list[str]:
        paths: list[str] = []
        for item in items or []:
            raw = item.get("path") if isinstance(item, dict) else item
            path = str(raw or "").strip()
            if path:
                paths.append(path)
        return paths

    return DeliveryCheck(
        deliver=[path for path in _paths(data.get("deliver")) if path in allowed],
        skip_reason=reason if reason in _SKIP_REASONS else "none",
        missing=[path for path in _paths(data.get("missing")) if path in allowed],
    )


def undelivered_notice(entries: list[dict[str, str]]) -> str:
    """未交付清单的系统提示文案；清单为空时返回空串。"""
    if not entries:
        return ""
    lines = ["以下文件已生成，但尚未发送给你："]
    for entry in entries:
        label = REASON_LABELS.get(entry.get("reason", ""), entry.get("reason", ""))
        lines.append(f"- {entry.get('path', '')}（{label}）" if label else f"- {entry.get('path', '')}")
    return "\n".join(lines)


def _delivery_check_thinking_kwargs(llm: Any) -> dict[str, Any]:
    """按模型族解析判定调用要携带的思考参数。

    复用 ``common.thinking`` 的厂商白名单：只有「始终思考」族（GLM-5.3 / Kimi K3）
    才下发低档位，避免 reasoning 吃满预算；其余模型（gpt-4o、claude、未知模型）
    不带思考参数——非推理模型收到 ``reasoning_effort`` 会被端点拒绝，导致判定恒失败。
    任何解析异常都按「不下发」处理，不让判定调用因适配出错而失败。
    """
    try:
        from jiuwenswarm.common.thinking.adapter import adapt_thinking
        from jiuwenswarm.common.thinking.types import thaw_llm_call_kwargs
    except ImportError:
        return {}
    try:
        profile = adapt_thinking("low", model=llm)
    except Exception:  # noqa: BLE001 - 适配失败不应影响判定
        return {}
    if profile.vendor_style not in _ALWAYS_ON_REASONING_STYLES:
        return {}
    return thaw_llm_call_kwargs(profile.llm_call_kwargs)


async def call_delivery_check_model(ctx: Any, system_prompt: str, user_prompt: str) -> str | None:
    """发起一次独立模型调用（不进入对话历史）；超时 / 不可用 / 无内容返回 None。

    走 ``llm.stream``：首包与空闲超时由模型配置决定，与对话循环同一套策略。
    非流式只能对整次调用套固定总超时，思考型模型在返回前没有任何产出，
    20s 的总预算会把仍在正常思考的判定误判成失败。
    整次调用另套 ``DELIVERY_CHECK_TOTAL_BUDGET_SECONDS`` 的宽松总上限，避免流持续
    吐分片时收尾被无限期拖住；超时同样返回 None。
    """
    agent = getattr(ctx, "agent", None)
    get_llm = getattr(agent, "_get_llm", None)
    if not callable(get_llm):
        # ctx.agent 是 DeepAgent 外壳：模型挂在内部 ReActAgent 上，外壳没有 _get_llm。
        get_llm = getattr(getattr(agent, "_react_agent", None), "_get_llm", None)
    if not callable(get_llm):
        return None
    try:
        llm = get_llm()
        thinking_kwargs = _delivery_check_thinking_kwargs(llm)
        parts: list[str] = []
        async with asyncio.timeout(DELIVERY_CHECK_TOTAL_BUDGET_SECONDS):
            async for chunk in llm.stream(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=DELIVERY_CHECK_MAX_TOKENS,
                # 仅「始终思考」族带最低思考档（见 _delivery_check_thinking_kwargs）。
                **thinking_kwargs,
                request_purpose="turn_closing_check",
            ):
                content = getattr(chunk, "content", None)
                if isinstance(content, list):
                    content = "".join(
                        item if isinstance(item, str) else str(getattr(item, "text", "") or "")
                        for item in content
                    )
                if isinstance(content, str) and content:
                    parts.append(content)
        content = "".join(parts)
    except TimeoutError:
        logger.warning(
            "[ArtifactDelivery] closing check model call exceeded total budget %.0fs",
            DELIVERY_CHECK_TOTAL_BUDGET_SECONDS,
        )
        return None
    except Exception as exc:  # noqa: BLE001 - 判定失败只降级，不让回合收尾失败
        logger.warning("[ArtifactDelivery] closing check model call failed: %s", exc)
        return None
    if not isinstance(content, str) or not content.strip():
        return None
    return content


__all__ = [
    "DELIVERY_CHECK_SYSTEM_PROMPT",
    "DELIVERY_NUDGE_ID_PREFIX",
    "DELIVERY_NUDGE_TOOL_NAME",
    "DELIVERY_SUMMARY_EXTRA_KEY",
    "REASON_LABELS",
    "REASON_NOT_ATTEMPTED",
    "REASON_SEND_FAILED",
    "REASON_VERSION_UPDATED",
    "DeliveryCheck",
    "call_delivery_check_model",
    "delivery_check_user_prompt",
    "file_version",
    "is_delivery_nudge",
    "parse_delivery_check",
    "partition_by_receipt",
    "path_key",
    "send_request_args",
    "send_request_paths",
    "undelivered_notice",
]
