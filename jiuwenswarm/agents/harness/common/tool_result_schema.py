# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""工具结果统一 schema（T1）：归一 + LLM 渲染的纯函数实现。

设计文档：GitCode openJiuwen/jiuwenswarm#5243（v3.0）§3/§4.2。
权威 schema：

    {"status": "success"|"error"|"timeout"|"cancelled",   # 工具级权威标识
     "success": bool,                                     # 兼容别名 == (status == "success")
     "error_code": str,                                   # 失败时必备（机读）
     "error_message": str,                                # 失败时必备（人读）；双写兼容键 "error"
     "data": Any,                                         # 业务载荷（非 dict 输入的载荷落点）
     "display": str,                                      # 可选展示文本
     ...原始业务键平铺保留（兼容区，阶段 D 收敛后移除）}

语义约束（实跑教训，勿删）：
- S1 status 是工具执行级语义；业务数据中的任务态（a2a forwarded/cancelled、
  deepresearch kind）不得映射为工具 status——原业务 status 键改名 biz_status 保留。
- S3 success 别名由归一点统一产出，覆盖工具自带的"说谎 success"。
- S4 多模态/图片载荷必须平铺保留在顶层（openjiuwen react_agent 提取依赖）。
- S5 兼容键 error 与 error_message 双写同值；ok/error_code 等既有键原样保留。
- 多模态像素不进 LLM 文本视图：渲染文本把 base64 data URL 换成占位符，
  结构化 ``data.multimodal`` 保持完整——像素由 image 块通道送达，文本副本是
  纯冗余（否则同一张图按文字计价会成倍膨胀 prompt）。

注意：``has_failure_signal`` / ``error_text_from_payload`` / ``business_failure_signal``
是全仓失败信号判定的**唯一实现**——消费方（``server/runtime/skill_turbo/runtime/tool_utils.py``
经委托、circuit_breaker / stream_event rail 经同语义增量识别）一律不得私有
复制判定逻辑；语义演进只改本模块，契约由 test_tool_utils_bash_parsing 与
test_tool_result_normalize_rail 共同钉住。

``business_failure_signal`` 与 ``has_failure_signal`` 职责不重叠：后者判通用错误标记
（与熔断器 ``_dict_has_error`` 逐字同源，不可扩展），前者判"成功的 RPC + 失败的业务态"
（``applied:false`` / ``status=rejected`` / ``failures`` 非空）。业务态不写进工具级
``status``（S1），只供 ``invoke_tool`` 结论与 ``tool_result`` 帧的 ``is_error`` 使用。
"""

from __future__ import annotations

import json
import re
from typing import Any

STATUS_SUCCESS = "success"
STATUS_ERROR = "error"
STATUS_TIMEOUT = "timeout"
STATUS_CANCELLED = "cancelled"
VALID_STATUSES = frozenset({STATUS_SUCCESS, STATUS_ERROR, STATUS_TIMEOUT, STATUS_CANCELLED})
# 工具返回值可自报的 status 子集。cancelled 不在其中（S2）：它只能由框架取消
# 路径（gateway 取消 / AgentServer 中断）产出——a2a 等业务数据的任务态
# cancelled 与工具级取消同形不同义，信任输入会把业务取消误标为工具取消。
TRUSTED_INPUT_STATUSES = frozenset({STATUS_SUCCESS, STATUS_ERROR, STATUS_TIMEOUT})

# 单个工具结果文本进入模型/事件帧前的统一上限。失败命令、全盘扫描、大文件
# 读入等场景可能一次返回数百万字符；不设限会让同一段文本被归一、错误提取、
# tiktoken 统计反复处理，并把事件帧撑到 WebSocket 单帧预算之外：无界的
# error_message 会让单帧超过 6MB 预算，传输层转成终止性错误，整次 invocation 失败。
# 只保留头尾并标注省略量；完整内容由工具层落盘（shell 的 <persisted-output>）。
MAX_TOOL_TEXT_CHARS = 60_000
# ``data`` 里的正文是工具业务载荷，不是展示文本：read_file 上限为 256KB，
# 若在归一阶段按 60000 裁掉，read_file_validation 的 NUL/控制字符检查会看不到
# 后半段，属于新的行为回归。这里保留更高的硬上限，只拦极端（多 MB）载荷；
# 模型视图与事件帧仍走 60000。
MAX_TOOL_DATA_TEXT_CHARS = 1_000_000
# ``display`` 不在这里裁剪：它由 stream_event_rail 按
# ``TOOL_RESULT_DISPLAY_MAX_CHARS`` 决定上限（0=不截断、上限 100000），
# 在这里硬裁 60000 会让该 env 对归一结果静默失效。
_TOOL_TEXT_CLIP_FIELDS = (
    "error_message",
    "error",
    "content",
    "message",
    "reason",
    "detail",
    "stdout",
    "stderr",
    "output",
)


def clip_tool_text(text: str, limit: int = MAX_TOOL_TEXT_CHARS) -> str:
    """Bound *text* to *limit* chars, keeping head and tail with a marker."""
    if limit <= 0 or len(text) <= limit:
        return text
    marker = (
        f"\n...[truncated {len(text) - limit} chars; "
        f"original {text.count(chr(10))} lines]...\n"
    )
    budget = limit - len(marker)
    if budget <= 0:
        return text[:limit]
    head_chars = (budget * 3) // 5
    tail_chars = budget - head_chars
    return f"{text[:head_chars]}{marker}{text[-tail_chars:] if tail_chars else ''}"

# 失败枚举（status 键的失败同义词）。合法业务态（forwarded/cancelled/persisted_only）
# 不在其中——见 skill_turbo tool_utils 同名约定的注释。
FAILURE_STATUS_VALUES = frozenset({"error", "failed", "failure"})
_FAILURE_FLAG_KEYS = ("is_error", "isError")
_FAILURE_TYPE_KEYS = ("result_type", "kind")

_ERROR_TEXT_KEYS = ("error", "error_summary", "error_msg", "errMessage")
# 统一 schema 字段名：与熔断器同源的 ``_ERROR_TEXT_KEYS`` 分开维护，
# 避免扩展 ``has_failure_signal`` 改变熔断器语义（parity 约束）。
_SCHEMA_ERROR_TEXT_KEYS = ("error_message", "errorMessage")
# 渲染视图里不应作为"业务兄弟键"重复输出的 schema 键
_RENDER_SCHEMA_KEYS = frozenset(
    {"status", "success", "error_code", "error_message", "error", "display", "data"}
)
# exit_code 族：与 circuit_breaker_rail._EXIT_KEYS / stream_event 同源四键
_EXIT_KEYS = ("exit_code", "exitCode", "returncode", "return_code")
# 历史占位字面量：工具层曾用 "none" 表示"无错误"，不能当失败文本。
# 与 circuit_breaker_rail 的错误判定保持同一哨兵规则：
#   str(err).strip() and str(err).strip().lower() != "none"
_NON_FAILURE_ERROR_SENTINELS = frozenset({"none"})
# boolish 字符串集合：与 circuit_breaker_rail.ToolResultErrorDetector 逐字同源
_BOOLISH_FALSE_VALUES = frozenset({"false", "0", "no"})
_BOOLISH_TRUE_VALUES = frozenset({"true", "1", "yes"})
_FALLBACK_ERROR_CODE = {
    STATUS_ERROR: "tool_error",
    STATUS_TIMEOUT: "tool_timeout",
    STATUS_CANCELLED: "tool_cancelled",
}
_EMPTY_ERROR_MESSAGE = "tool failed without details"

_EXIT_CODE_PREFIX = re.compile(r"^\s*Exit code (\d+)", re.IGNORECASE)

# 失败独有纯文本前缀 → 机读 error_code。准入标准：成功结果绝不会以其开头。
# 权限 rail / ask_user 的 skip 拒绝以 ``reject(tool_result=...)`` 写纯文本；
# 不在归一阶段识别，统一 schema 就会把"拒绝执行"判成 success=True——模型据此
# 认为工具已运行，而历史统计与前端又各自判失败。前缀语义只在本模块维护，
# 消费方（stream / invoke_tool / stats / perf）一律委托本函数。
_PLAIN_TEXT_FAILURE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("[TOOL_NOT_AVAILABLE]", "tool_not_available"),
    ("[PERMISSION_DENIED]", "permission_denied"),
    ("[PERMISSION_REJECTED]", "permission_rejected"),
    ("[INVALID_ARGUMENT]", "invalid_argument"),
    ("MCP error", "mcp_tool_error"),
    ("[ERROR]", "tool_error"),
)
# 公开的前缀准入表（只读）：消费方（如 stream_event_rail 的嵌套扫描）从这里
# 派生，禁止再抄一份硬编码元组。
PLAIN_TEXT_FAILURE_PREFIXES: tuple[str, ...] = tuple(
    prefix for prefix, _ in _PLAIN_TEXT_FAILURE_PREFIXES
)


def plain_text_failure_signal(text: str) -> tuple[bool, str]:
    """纯文本失败判定的唯一实现：返回 ``(failed, error_code)``。

    覆盖失败独有前缀（权限拒绝 / 参数非法 / 工具不可用 / MCP 传输错误 /
    通用 ``[ERROR]``）、短 ``Error:`` 首行与非零 ``Exit code``。成功工具
    正文可能恰好以 ``Error:`` 开头，因此该前缀只认短首行——与
    :func:`_normalize_text` 的既有容忍度一致。
    """
    stripped = text.strip()
    if not stripped:
        return False, ""
    for prefix, error_code in _PLAIN_TEXT_FAILURE_PREFIXES:
        if stripped.startswith(prefix):
            return True, error_code
    if (
        stripped.startswith("Error:")
        and len(stripped.splitlines()[0]) <= 200
        and len(stripped) <= 500
    ):
        return True, "tool_error"
    exit_match = _EXIT_CODE_PREFIX.match(stripped)
    if exit_match is not None and int(exit_match.group(1)) != 0:
        return True, "tool_exit_code"
    return False, ""


def boolish_false(value: Any) -> bool:
    """boolish 假值：``False`` 或字符串 "false"/"0"/"no"。

    与 ``circuit_breaker_rail.ToolResultErrorDetector._boolish_false`` /
    ``stream_event_rail._boolish_false`` 逐字同源——三方判定必须一致，
    否则会出现"熔断器计失败、归一判成功"的语义分裂（CR-4）。
    """
    if value is False:
        return True
    return isinstance(value, str) and value.strip().lower() in _BOOLISH_FALSE_VALUES


def boolish_true(value: Any) -> bool:
    """boolish 真值：``True`` 或字符串 "true"/"1"/"yes"。"""
    if value is True:
        return True
    return isinstance(value, str) and value.strip().lower() in _BOOLISH_TRUE_VALUES


def _is_failure_error_value(value: Any) -> bool:
    """错误键是否携带失败文本：非空且排除占位字面量 "none"（大小写不敏感）。

    与 ``circuit_breaker_rail.ToolResultErrorDetector._dict_has_error`` 的
    错误文本判定保持一致（两处容忍度必须相同，否则会出现"归一判失败、
    熔断器判成功"的语义分裂）。
    """
    if value is None:
        return False
    text = str(value).strip()
    return bool(text) and text.lower() not in _NON_FAILURE_ERROR_SENTINELS


def has_failure_signal(payload: dict) -> bool:
    """dict 载荷是否携带 success 键之外的结构化失败信号。"""
    if boolish_false(payload.get("ok")):
        return True
    for key in _FAILURE_FLAG_KEYS:
        if boolish_true(payload.get(key)):
            return True
    status = payload.get("status")
    if isinstance(status, str) and status.strip().lower() in FAILURE_STATUS_VALUES:
        return True
    for key in _FAILURE_TYPE_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value.strip().lower() == "error":
            return True
    # 错误文本键非空才算失败文本；"none" 占位字面量不算（哨兵规则与
    # circuit_breaker_rail 一致，见 _is_failure_error_value）
    for key in _ERROR_TEXT_KEYS:
        if _is_failure_error_value(payload.get(key)):
            return True
    # exit_code 族：与 circuit_breaker / stream_event 同源四键（int 且非 0）。
    # 语义必须与 ToolResultErrorDetector._dict_has_error 完全一致（parity 测试
    # 钉住）；exitCode=None 表示软超时，不命中。
    for key in _EXIT_KEYS:
        code = payload.get(key)
        if isinstance(code, int) and code != 0:
            return True
    return False


def error_text_from_payload(payload: dict) -> str:
    """从 dict 载荷提取人读错误文本（error 之外的兜底键链）。

    仅返回有意义的文本：占位字面量 "none" 不当作错误信息（与
    has_failure_signal 的哨兵规则一致）。
    """
    for key in _ERROR_TEXT_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and _is_failure_error_value(value):
            return value
    for key in _SCHEMA_ERROR_TEXT_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and _is_failure_error_value(value):
            return value
    if has_failure_signal(payload):
        for key in ("message", "content"):
            value = payload.get(key)
            if isinstance(value, str) and _is_failure_error_value(value):
                return value
    return ""


def _is_failure_payload(payload: dict) -> bool:
    """载荷整体是否为失败：结构化失败信号或显式 ``success=false``。

    不能直接扩展 ``has_failure_signal``（它与熔断器逐字同源）；嵌套 data 的
    ``success=false`` 与统一 schema 的 ``error_message`` 键只在归一判定里按
    失败处理。
    """
    if has_failure_signal(payload) or boolish_false(payload.get("success")):
        return True
    return any(
        _is_failure_error_value(payload.get(key))
        for key in _SCHEMA_ERROR_TEXT_KEYS
    )


# 业务态失败：部分 MCP 服务把"操作被拒绝"表达为一次**成功**的 RPC——
# ``{"applied": false, "status": "rejected", "failures": [...]}``。这种载荷没有
# 通用错误键（error / success / is_error），而 ``has_failure_signal`` 的
# status 白名单刻意只收 error/failed/failure（合法业务态不进），因此归一判定
# 会把它当成功。但"成功的 RPC + 失败的业务态"绝不能上报为 tool success：
# 模型据此误以为改动已生效，前端也不会提示。
# 这里只认三种高置信信号，且 dry-run 显式排除（dryRun 下 applied=false 是正常的）：
#   1. status ∈ {rejected, denied, blocked, cancelled}（cancelled 顶层对齐
#      perf/stats 基线；归一后为 biz_status，先于伪造的 success=true 判定）
#   2. failures / errors 列表非空
#   3. applied=false（非 dry-run）
_BUSINESS_FAILURE_STATUSES = frozenset({"rejected", "denied", "blocked", STATUS_CANCELLED})
_DRY_RUN_KEYS = ("dry_run", "dryRun")
_FAILURE_LIST_KEYS = ("failures", "errors")
_BUSINESS_FAILURE_TEXT_KEYS = ("error", "error_message", "message", "reason", "detail", "content")


def _business_error_text(payload: dict) -> str:
    """从业务态失败载荷里抽取人读原因（优先 failures[0].error 一族）。"""
    text = error_text_from_payload(payload)
    if text:
        return text
    for key in _FAILURE_LIST_KEYS:
        items = payload.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            for text_key in _BUSINESS_FAILURE_TEXT_KEYS:
                value = item.get(text_key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        for item in items:
            if isinstance(item, str) and item.strip():
                return item.strip()
    for key in ("message", "content"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def business_failure_signal(value: Any, *, _depth: int = 0) -> tuple[bool, str]:
    """识别"成功的 RPC + 失败的业务态"载荷，返回 ``(failed, error_text)``。

    与 ``has_failure_signal`` 互补、不重叠：后者判通用错误标记（且与熔断器逐字
    同源，不可扩展），本函数只判业务拒绝态与顶层取消态。判定口径（四选一即失败）：
    ``status ∈ {rejected, denied, blocked, cancelled}`` / ``failures`` 非空 /
    ``applied=false 且非 dry-run``。同一层显式 ``success=true`` 优先（与
    ``has_failure_signal`` 的 success 优先序一致）；包装器的 success 不掩盖内层失败，
    由调用方逐层下探。

    ``value`` 可以是 dict / list / str；str 会先尝试 JSON 解析，解析不成再走
    ``normalize_tool_result``（覆盖 ``[ERROR]`` / ``MCP error`` / Exit code 等
    失败独有文本前缀）。深度上限 4 层，防递归载荷打爆栈。

    **list 分支与 ``normalize_tool_result`` 同口径**：只有全部单项失败才算失败。
    部分成功是真实业务语义（见 ``normalize_tool_result`` 的 list 分支）；混合
    批量结果（如 3 项成功 1 项被拒）若在此判失败，会经 ``_unwrap_tool_failure``
    把 ``invoke_tool`` 标成失败并计入 ``tool_failure_loop``，与既有契约相反。
    """
    if _depth > 4:
        return False, ""
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return False, ""
        if stripped[0] in "{[":
            try:
                parsed = json.loads(stripped)
            except ValueError:
                parsed = None
            if isinstance(parsed, (dict, list)):
                return business_failure_signal(parsed, _depth=_depth + 1)
        normalized = normalize_tool_result(stripped)
        if normalized.get("status") != STATUS_SUCCESS:
            return True, str(normalized.get("error_message") or stripped)
        return False, ""
    if isinstance(value, (list, tuple)):
        # 全部单项失败才算失败；部分成功是真实业务语义。与
        # ``normalize_tool_result`` 的 list 分支同口径，避免混合批量结果被
        # ``_unwrap_tool_failure`` 判成整体失败（进而触发连续失败熔断）。
        if not value:
            return False, ""
        first_text = ""
        for item in value:
            failed, text = business_failure_signal(item, _depth=_depth + 1)
            if not failed:
                return False, ""
            if not first_text:
                first_text = text
        return True, first_text
    if not isinstance(value, dict):
        return False, ""

    # 归一后的业务状态被改名为 biz_status；归一器补写的 success=true 是
    # 工具级别名，不应掩盖"业务拒绝"这一独立信号（S1：业务态不进工具级
    # status，但帧 / invoke_tool / 统计仍必须判失败）。
    biz_status = value.get("biz_status")
    if isinstance(biz_status, str) and biz_status.strip().lower() in _BUSINESS_FAILURE_STATUSES:
        stripped_status = biz_status.strip()
        return True, _business_error_text(value) or f"tool reported status={stripped_status}"

    # 显式 success=true 在本层优先：与 has_failure_signal / _dict_has_error 的
    # success 优先序一致（S3 别名压过其它字段）。包装器自己的 success 不掩盖
    # 内层失败——调用方会逐层下探 result / data。
    if boolish_true(value.get("success")):
        return False, ""

    status = value.get("status")
    if isinstance(status, str) and status.strip().lower() in _BUSINESS_FAILURE_STATUSES:
        stripped_status = status.strip()
        return True, _business_error_text(value) or f"tool reported status={stripped_status}"

    for key in _FAILURE_LIST_KEYS:
        items = value.get(key)
        if isinstance(items, list) and items:
            return True, _business_error_text(value) or f"tool reported {len(items)} failed operation(s)"

    if boolish_false(value.get("applied")) and not any(
        boolish_true(value.get(key)) for key in _DRY_RUN_KEYS
    ):
        return True, _business_error_text(value) or "tool reported applied=false"

    return False, ""


# 包装器常用的载荷下探键：``result`` 是 invoke_tool / MCP 包装，``data`` 是
# ToolOutput 载荷，``raw_output`` / ``rawOutput`` 是命令类工具原始输出。
_ENVELOPE_KEYS = ("result", "data", "raw_output", "rawOutput")
_TOOL_FAILURE_MAX_DEPTH = 4


def _parse_json_object(text: str) -> dict[str, Any] | list[Any] | None:
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, (dict, list)) else None


def _failure_text_from_value(value: Any, normalized: dict[str, Any]) -> str:
    """失败载荷的人读文本：error 对象/字符串 → 通用错误键 → 归一结果。"""
    if isinstance(value, BaseException):
        return str(value).strip()
    if isinstance(value, dict):
        error = value.get("error")
        if isinstance(error, dict):
            for key in ("message", "msg", "code", "error_message"):
                text = error.get(key)
                if isinstance(text, str) and text.strip():
                    return text.strip()
        if isinstance(error, str) and error.strip() and error.strip().lower() != "none":
            return error.strip()
        text = error_text_from_payload(value)
        if text:
            return text
    message = normalized.get("error_message")
    if isinstance(message, str) and message.strip():
        return message.strip()
    return value.strip() if isinstance(value, str) else ""


def tool_failure_signal(
    value: Any, *, _depth: int = 0
) -> tuple[bool, str, str]:
    """统一失败判定：返回 ``(failed, error_text, error_code)``。

    单一实现覆盖四类信号，消费方（``invoke_tool`` / stream 帧 / 历史统计 /
    perf）一律委托本函数，不得私有复制：

    1. 结构化失败（``success=false`` / ``status∈error`` / ``is_error`` /
       非零 exit_code / 嵌套 data 失败）——经 ``normalize_tool_result``；
    2. 业务拒绝态（``applied=false`` / ``status∈rejected`` / ``failures``）——
       经 ``business_failure_signal``；
    3. 纯文本失败前缀（权限拒绝 / 参数非法 / ``[ERROR]`` / ``MCP error`` /
       ``Exit code``）——经 ``plain_text_failure_signal``；
    4. 包装信封（``result`` / ``data`` / ``raw_output`` / ``rawOutput``）逐层
       下探，任一键失败即失败；JSON 字符串先解析再判断，避免对正文套正则。

    深度上限 4 层；list 与 ``normalize_tool_result`` 同口径（全部单项失败
    才算失败）。
    """
    if value is None or _depth > _TOOL_FAILURE_MAX_DEPTH:
        return False, "", ""
    if isinstance(value, BaseException):
        return True, str(value).strip(), "tool_exception"
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return False, "", ""
        if stripped[0] in "{[":
            parsed = _parse_json_object(stripped)
            if isinstance(parsed, (dict, list)):
                return tool_failure_signal(parsed, _depth=_depth + 1)
    normalized = normalize_tool_result(value)
    if normalized.get("status") != STATUS_SUCCESS:
        return (
            True,
            _failure_text_from_value(value, normalized),
            str(normalized.get("error_code") or "tool_error"),
        )
    business_failed, business_text = business_failure_signal(value)
    if business_failed:
        cancelled = isinstance(value, dict) and any(
            isinstance(value.get(key), str)
            and value.get(key).strip().lower() == STATUS_CANCELLED
            for key in ("status", "biz_status")
        )
        return True, business_text, "tool_cancelled" if cancelled else "business_failure"
    if isinstance(value, dict):
        for key in _ENVELOPE_KEYS:
            inner = value.get(key)
            if inner is value:
                continue
            if isinstance(inner, str):
                parsed = _parse_json_object(inner)
                if parsed is not None:
                    inner = parsed
            if not isinstance(inner, (dict, list, str)):
                continue
            failed, text, error_code = tool_failure_signal(inner, _depth=_depth + 1)
            if failed:
                return True, text, error_code
    return False, "", ""


def _failure_detail_text(payload: dict, *, allow_text_fallback: bool = False) -> str:
    """失败载荷的人读详情：错误键 → message / content。

    message/content 默认只有在该载荷自身可判定为失败时才作为错误文本；否则
    顶层成功文案（如 ``{"status": "success", "message": "found 3 results"}``）
    会覆盖嵌套失败的真实原因。父载荷已判定失败时，嵌套 data 的 message/content
    可经 ``allow_text_fallback`` 作为详情读取。
    """
    text = error_text_from_payload(payload)
    if text:
        return text
    if not allow_text_fallback and not _is_failure_payload(payload):
        return ""
    for key in ("message", "content"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _finalize(
    normalized: dict[str, Any],
    *,
    status: str,
    error_code: str | None = None,
    error_message: str | None = None,
) -> dict[str, Any]:
    """填充 success 别名与失败字段（schema 收口唯一出口）。"""
    normalized["status"] = status
    normalized["success"] = status == STATUS_SUCCESS
    if status != STATUS_SUCCESS:
        fallback_code = _FALLBACK_ERROR_CODE[STATUS_ERROR]
        normalized["error_code"] = str(
            error_code or _FALLBACK_ERROR_CODE.get(status, fallback_code)
        )
        message = error_message if isinstance(error_message, str) and error_message.strip() else _EMPTY_ERROR_MESSAGE
        normalized["error_message"] = message
        # S5：兼容键 error 双写（存量消费方读 error 键）；"none" 占位字面量
        # 视为无意义，替换为真实错误文本
        if not _is_failure_error_value(normalized.get("error")):
            normalized["error"] = message
    _clip_normalized_text_fields(normalized)
    return normalized


def build_failure_result(
    error_message: str,
    *,
    error_code: str = "tool_error",
    status: str = STATUS_ERROR,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造完整统一 schema 的失败结果（供包装器直接返回）。

    ``invoke_tool`` 这类嵌套调用器不保证经过归一 rail（code/team/auto_harness
    未挂载），返回值必须自带 ``status/success/error_code/error_message``；
    消费方跳过归一直接读时也不能得到半套 schema。文案与 ``error`` 兼容键
    双写由 :func:`_finalize` 统一产出。
    """
    payload: dict[str, Any] = dict(extra or {})
    return _finalize(
        payload,
        status=status,
        error_code=error_code,
        error_message=error_message,
    )


def _clip_normalized_text_fields(normalized: dict[str, Any]) -> None:
    """Bound every text field the model/frame can carry (in place).

    ``data`` is shallow-copied before clipping so the original tool result
    object (kept for ``raw_output``) is not mutated.
    """
    for key in _TOOL_TEXT_CLIP_FIELDS:
        value = normalized.get(key)
        if isinstance(value, str):
            normalized[key] = clip_tool_text(value)
    data = normalized.get("data")
    if isinstance(data, str) and len(data) > MAX_TOOL_DATA_TEXT_CHARS:
        normalized["data"] = clip_tool_text(data, MAX_TOOL_DATA_TEXT_CHARS)
    elif isinstance(data, dict):
        clipped_data: dict[str, Any] | None = None
        for key in ("content", "stdout", "stderr", "output", "message", "reason", "detail"):
            value = data.get(key)
            if isinstance(value, str) and len(value) > MAX_TOOL_DATA_TEXT_CHARS:
                clipped_data = dict(data) if clipped_data is None else clipped_data
                clipped_data[key] = clip_tool_text(value, MAX_TOOL_DATA_TEXT_CHARS)
        if clipped_data is not None:
            normalized["data"] = clipped_data


def _flatten_data(normalized: dict[str, Any], data: Any) -> None:
    """把 dict 形态的 data 业务键平铺到顶层（不覆盖工具级键，S4 依赖）。"""
    if not isinstance(data, dict):
        return
    for key, value in data.items():
        if key in ("status", "success", "error_code", "error_message", "data", "display"):
            continue
        normalized.setdefault(key, value)


def _normalize_tool_output(result: Any) -> dict[str, Any]:
    """openjiuwen ToolOutput（属性型 success/data/error）平铺展开。"""
    success = getattr(result, "success", None)
    data = getattr(result, "data", None)
    error = getattr(result, "error", None)
    parsed_data = (
        _parse_json_object(data) if isinstance(data, str) and data.lstrip()[:1] in "{[" else None
    )
    data_failure = False
    detail_source: dict[str, Any] | None = None
    if isinstance(data, dict):
        data_failure = _is_failure_payload(data)
        detail_source = data
    elif isinstance(parsed_data, dict):
        data_failure = _is_failure_payload(parsed_data)
        if data_failure:
            detail_source = parsed_data
    elif isinstance(parsed_data, list) and parsed_data:
        data_failure = all(_list_item_failed(item) for item in parsed_data)
    failure = boolish_false(success)
    if (
        boolish_true(success)
        and (data_failure or _is_failure_error_value(error))
    ):
        # 说谎 success：data 携带失败信号（含 success=false）或 error 携带
        # 错误文本时按失败（与 skill_turbo get_tool_success 同语义）。
        failure = True
    normalized: dict[str, Any] = {"data": data}
    if isinstance(error, str) and error.strip():
        normalized["error"] = error
    _flatten_data(normalized, data)
    if failure:
        # 失败详情可能只在 data 里（如 SearchOutput(data={"status": ..., "message": ...})，
        # error 默认 None）：不回退会退化成通用文案，模型看不到真实原因。
        message = error if isinstance(error, str) and error.strip() else ""
        if not message and detail_source is not None:
            message = _failure_detail_text(detail_source, allow_text_fallback=True)
            if not message:
                for key in ("message", "content"):
                    value = detail_source.get(key)
                    if isinstance(value, str) and value.strip():
                        message = value
                        break
        return _finalize(normalized, status=STATUS_ERROR, error_message=message or None)
    return _finalize(normalized, status=STATUS_SUCCESS)


def _normalize_dict(result: dict) -> dict[str, Any]:
    """dict 输入归一（含业务 status 改名 biz_status，S1/S2）。"""
    original_status = result.get("status")
    conforming = isinstance(original_status, str) and original_status.strip().lower() in TRUSTED_INPUT_STATUSES
    if conforming:
        # 已符合 schema：透传 + 补齐；显式 cancelled/timeout 尊重工具自报，
        # 但 success/error 态仍受失败信号压制（S3）
        normalized = dict(result)
        status = str(original_status).strip().lower()
        nested = result.get("data")
        nested_failure = isinstance(nested, dict) and _is_failure_payload(nested)
        if status in (STATUS_ERROR, STATUS_SUCCESS) and (
            _is_failure_payload({k: v for k, v in result.items() if k != "status"})
            or nested_failure
        ):
            status = STATUS_ERROR
        if status == STATUS_SUCCESS:
            # success 态带非空 error 键自相矛盾，按失败处理（防止假成功逃逸）；
            # "none" 占位字面量不算矛盾（哨兵规则同上）。boolish 的
            # success="false" 同样按失败处理（与熔断器同语义，CR-4）。
            if _is_failure_error_value(normalized.get("error")) or boolish_false(
                normalized.get("success")
            ):
                status = STATUS_ERROR
        nested_error = error_text_from_payload(nested) if nested_failure else ""
        detail_error = ""
        if status == STATUS_ERROR:
            # status 已是失败态时 message/content 也是失败详情（含 success=false
            # 压过 success status 的形状），不能因为没带 error 键就退化成通用文案。
            detail_error = _failure_detail_text(normalized)
            if not detail_error and isinstance(nested, dict):
                # 父载荷已是失败态，嵌套 data 的 message/content 也是详情
                detail_error = _failure_detail_text(nested, allow_text_fallback=True)
        return _finalize(
            normalized,
            status=status,
            error_code=normalized.get("error_code"),
            error_message=(
                normalized.get("error_message")
                or normalized.get("error")
                or nested_error
                or detail_error
            ),
        )

    data = result.get("data")
    nested_failure = isinstance(data, dict) and _is_failure_payload(data)
    failure = _is_failure_payload(result) or nested_failure
    normalized = dict(result)
    if "status" in normalized:
        # S1：业务 status 改名保留，避免与工具级 status 撞键
        normalized.setdefault("biz_status", normalized.pop("status"))
    if failure:
        message = ""
        if nested_failure and isinstance(data, dict):
            # 嵌套失败原因优先于顶层文案：顶层可能是成功 message / 大段 content
            message = _failure_detail_text(data, allow_text_fallback=True)
        if not message:
            message = _failure_detail_text(result)
        if not message and isinstance(data, dict):
            message = _failure_detail_text(data, allow_text_fallback=True)
        return _finalize(
            normalized,
            status=STATUS_ERROR,
            error_code=normalized.get("error_code") if isinstance(normalized.get("error_code"), str) else None,
            error_message=message or None,
        )
    # 无任何失败信号：默认 success（内容经 LLM 视图/前端呈现）。工具失败必须
    # 携带信号——新增工具的 AST 静态扫描守门属阶段 D 计划，尚未实现。
    return _finalize(normalized, status=STATUS_SUCCESS)


def _normalize_text(text: str) -> dict[str, Any]:
    """文本输入归一：JSON 对象 / 失败独有前缀 / Exit code N。

    JSON 字符串必须先解析再按 dict 规则归一：上游不可重试契约
    （``tool_result_contract.build_non_retryable_tool_result``）与
    deepresearch 等工具以 JSON 字符串携带 ``success: false``，按纯文本
    处理会被误判为成功（假成功）。
    """
    stripped = text.strip()
    if not stripped:
        return _finalize({"data": {"content": text}}, status=STATUS_SUCCESS)
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            return _normalize_dict(parsed)
    failed, error_code = plain_text_failure_signal(text)
    if failed:
        # 拒绝执行 ≠ 成功。前缀语义（含权限拒绝 / 参数非法）由
        # ``plain_text_failure_signal`` 单一维护，见该函数 docstring。
        return _finalize(
            {"display": stripped, "data": {"content": text}},
            status=STATUS_ERROR,
            error_code=error_code,
            error_message=stripped,
        )
    # 无任何失败信号：默认 success（内容经 LLM 视图/前端呈现）。工具失败必须
    # 携带信号——新增工具的 AST 静态扫描守门属阶段 D 计划，尚未实现。
    return _finalize({"display": stripped, "data": {"content": text}}, status=STATUS_SUCCESS)


def _list_item_failed(item: Any) -> bool:
    """list 结果的单项是否为失败项（boolish success=false 或结构化失败信号）。"""
    if not isinstance(item, dict):
        return False
    return _is_failure_payload(item)


def normalize_tool_result(result: Any) -> dict[str, Any]:
    """把任意工具返回形状归一为统一 schema dict（v3.0 §4.2 行为矩阵）。"""
    if result is None:
        # 空结果非失败；调用方（rail）对 None 保持原样，不进入本函数
        return _finalize({"data": None}, status=STATUS_SUCCESS)
    if isinstance(result, BaseException):
        # 异常对象作为返回值（沙箱 fs 链路实测：build_error 异常对象成为
        # tool_result，str() 即错误文本）——按定义是失败，零误伤风险
        return _finalize(
            {"data": None},
            status=STATUS_ERROR,
            error_code="tool_exception",
            error_message=str(result) or result.__class__.__name__,
        )
    if isinstance(result, dict):
        return _normalize_dict(result)
    if isinstance(result, str):
        return _normalize_text(result)
    if isinstance(result, list):
        items = result
        item_failures = [item for item in items if _list_item_failed(item)]
        # 全部单项失败才算失败；部分成功是真实业务语义。
        # 与 ``business_failure_signal`` 的 list 分支同口径（那边同样要求全部
        # 单项失败），避免 invoke_tool 结论与工具级 status 对混合批量结果分叉。
        all_failed = bool(items) and len(item_failures) == len(items)
        normalized: dict[str, Any] = {"results": items, "data": {"results": items}}
        if all_failed:
            first_error = _failure_detail_text(item_failures[0]) if item_failures else ""
            return _finalize(
                normalized,
                status=STATUS_ERROR,
                error_code="tool_batch_error",
                error_message=first_error or f"all {len(items)} items failed",
            )
        return _finalize(normalized, status=STATUS_SUCCESS)
    if hasattr(result, "success"):
        return _normalize_tool_output(result)
    # 其余对象退化为文本路径
    return _normalize_text(str(result))


def render_tool_result_for_llm(normalized: dict[str, Any]) -> str:
    """LLM 视图渲染（S6）：失败给错误文本，成功给 display / content / JSON。

    最终结果再经过 :func:`clip_tool_text` 兜底，任何形状（包括 JSON 视图里
    非 ``content`` 键携带的大载荷）都不会把无界文本带进模型上下文。

    成功路径禁止直接 dump 整个 normalized：``_flatten_data`` 会把 data 的业务键
    平铺到顶层而 data 键本身仍保留完整载荷，整体 dump 会让多模态 base64 /
    write_file 的 original_file 等大载荷在 LLM 上下文中出现两份。这里保持
    框架 ``_build_tool_message_content`` 的 content 提取语义（data["content"]
    优先），其余情况只 dump data 或（无 data 的 dict 输入）normalized。

    ``data["content"]`` 不存在时走 JSON 视图，多模态像素此时只能靠占位符保留
    在文本之外：像素有正规通道（``data.multimodal`` → react_agent 提升出的
    image 块），文本里的 base64 属于冗余副本。flash 多文件 ``read_file`` 的
    ``{"files": [{"multimodal": [...]}], "multimodal": [...]}`` 两层都带副本，
    按文本 token 计量可达百万级并触发端点 input token limit 拒收
    （2026-11-25 事故：3 张 1.3MB 扫描页 → 5MB 文本 → 超 1,048,576）。
    与 agent-core ``_build_tool_message_content`` 的占位符同一语义：仅对携带
    ``multimodal`` 通道的结果生效，普通工具输出里的 data URL 是数据本身，不动。
    """
    return clip_tool_text(_render_tool_result_for_llm_impl(normalized))


def _render_tool_result_for_llm_impl(normalized: dict[str, Any]) -> str:
    """Unbounded rendering body; call :func:`render_tool_result_for_llm` instead."""
    display = normalized.get("display")
    if isinstance(display, str) and display.strip():
        return display
    status = normalized.get("status")
    if status != STATUS_SUCCESS:
        message = normalized.get("error_message")
        if isinstance(message, str) and message.strip():
            return message
    data = normalized.get("data")
    if isinstance(data, dict):
        content = data.get("content")
        if isinstance(content, str) and content.strip():
            return content
        # 只 dump data 会丢掉同级的 meta/summary/warnings 等兄弟键（模型看到的
        # 信息比改动前少）；把非 schema/非 data 内已有的兄弟键并回视图。
        merged = dict(data)
        for key, value in normalized.items():
            if key in _RENDER_SCHEMA_KEYS or key in merged:
                continue
            merged[key] = value
        return _json_text_redacting_multimodal(merged)
    if data is not None:
        return _json_text(data)
    return _json_text(normalized)


#: 多模态载荷的传输编码形态（``data:<mime>;base64,<payload>``）。裸 base64 文本
#: （无 data: 前缀）不匹配，不受影响。
_MULTIMODAL_DATA_URL_RE = re.compile(r"data:[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=]+")
_MULTIMODAL_PAYLOAD_PLACEHOLDER = "<multimodal payload omitted>"


def _has_multimodal_channel(data: Any) -> bool:
    """结果是否带 ``multimodal`` 通道（顶层，或列表元素 ``files[*]`` 里）。"""
    if not isinstance(data, dict):
        return False
    multimodal = data.get("multimodal")
    if isinstance(multimodal, list) and multimodal:
        return True
    files = data.get("files")
    if isinstance(files, list):
        return any(_has_multimodal_channel(item) for item in files)
    return False


def _json_text_redacting_multimodal(value: Any) -> str:
    """紧凑 JSON 序列化；带 ``multimodal`` 通道时把数据 URL 的 base64 换成占位符。

    输出仍是同结构的 JSON，只是 ``data:<mime>;base64,<payload>`` 的 payload 段被
    换成占位符——模型看到的键、层级、元数据（路径 / 尺寸 / mime）都不变。像素有
    正规通道（``data.multimodal`` → react_agent 提升出的 image 块），文本里的
    base64 是按文本 token 计量的冗余副本。无 multimodal 通道的结果原样序列化：
    普通工具（bash 等）输出里的 data URL 是数据本身，清掉即丢数据。
    """
    text = _json_text(value)
    if _has_multimodal_channel(value) and "base64," in text:
        return _MULTIMODAL_DATA_URL_RE.sub(
            lambda match: match.group(0).split(",", 1)[0] + "," + _MULTIMODAL_PAYLOAD_PLACEHOLDER,
            text,
        )
    return text


def _json_text(value: Any) -> str:
    """紧凑 JSON 序列化；非可序列化对象退化为 str。"""
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        return str(value)


__all__ = [
    "MAX_TOOL_DATA_TEXT_CHARS",
    "MAX_TOOL_TEXT_CHARS",
    "PLAIN_TEXT_FAILURE_PREFIXES",
    "STATUS_CANCELLED",
    "STATUS_ERROR",
    "STATUS_SUCCESS",
    "STATUS_TIMEOUT",
    "TRUSTED_INPUT_STATUSES",
    "VALID_STATUSES",
    "boolish_false",
    "boolish_true",
    "build_failure_result",
    "business_failure_signal",
    "clip_tool_text",
    "error_text_from_payload",
    "has_failure_signal",
    "normalize_tool_result",
    "plain_text_failure_signal",
    "render_tool_result_for_llm",
    "tool_failure_signal",
]
