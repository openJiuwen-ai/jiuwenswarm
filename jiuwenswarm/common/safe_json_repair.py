"""json_repair 统一安全包装（GHSA-xf7x-x43h-rpqh 缓解）。

``json_repair`` 逐字符扫描输入，恶意或畸形的超长 JSON 会让修复过程长时间占用 CPU。
本仓所有 ``json_repair`` 调用统一经本模块，提供三道保护：

1. 长度上限：输入字符数超过上限时**不调用** ``json_repair``，立即返回失败并记 warning；
2. 超时保护：修复在工作线程中执行，超过时限后调用方立即返回失败并记 warning。
   Python 无法安全强杀线程，超时只是调用方停止等待，工作线程会继续运行直到自然结束；
3. 并发闸门：在途修复线程（含超时后被遗弃、仍在运行的线程）数量受
   ``MAX_CONCURRENT_REPAIRS`` 约束，槽位已满时立即返回失败并记 warning、不新建线程。
   因此最坏资源占用由长度上限（单次耗时）+ 并发闸门（线程数）共同约束，而非单靠超时。

``json_repair`` 采用惰性导入（仅在真正需要修复时加载），避免包导入/启动链提前加载。
任何异常都被收敛为失败返回值（不向调用方抛出），失败值与未修复/解析失败时的既有
降级路径一致。阈值默认值可用环境变量覆盖，非正值/非有限值一律回退默认值（不允许关闭保护）。
"""

from __future__ import annotations

import logging
import math
import os
import threading
from typing import Any

logger = logging.getLogger(__name__)

# 默认 256 KiB 字符：覆盖常见工具参数与 LLM 响应（如 deepresearch 模型输出上限 64 KiB），
# 同时把单次 json_repair 的最坏耗时控制在可接受范围；因超时后线程仍会继续运行，
# 上限不宜放大到 MiB 级。
DEFAULT_MAX_CHARS = 256 * 1024
DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_CHARS_ENV = "JIUWENSWARM_JSON_REPAIR_MAX_CHARS"
TIMEOUT_ENV = "JIUWENSWARM_JSON_REPAIR_TIMEOUT_SECONDS"
MAX_CONCURRENT_REPAIRS = 4

# 在途修复槽位（含超时后被遗弃、仍在运行的工作线程）；满则快速失败。
_repair_slots = threading.BoundedSemaphore(MAX_CONCURRENT_REPAIRS)


class _RepairTimeoutError(Exception):
    """json_repair 修复超出时限。"""


class _RepairBusyError(Exception):
    """在途修复线程数已达并发上限。"""


def _load_json_repair() -> Any:
    """惰性导入 ``json_repair``，避免导入本模块时提前加载。"""
    import json_repair

    return json_repair


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        logger.warning("[json_repair_guard] invalid %s=%r, fallback to default %d", name, raw, default)
        return default
    if not math.isfinite(value):
        logger.warning("[json_repair_guard] invalid %s=%r, fallback to default %d", name, raw, default)
        return default
    return value if value > 0 else default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        logger.warning("[json_repair_guard] invalid %s=%r, fallback to default %s", name, raw, default)
        return default
    if not math.isfinite(value):
        logger.warning("[json_repair_guard] invalid %s=%r, fallback to default %s", name, raw, default)
        return default
    return value if value > 0 else default


def _resolve_max_chars(max_chars: int | None) -> int:
    if max_chars is None:
        return _env_int(MAX_CHARS_ENV, DEFAULT_MAX_CHARS)
    return max_chars if max_chars > 0 else DEFAULT_MAX_CHARS


def _resolve_timeout(timeout: float | None) -> float:
    if timeout is None:
        return _env_float(TIMEOUT_ENV, DEFAULT_TIMEOUT_SECONDS)
    return timeout if math.isfinite(timeout) and timeout > 0 else DEFAULT_TIMEOUT_SECONDS


def _run_with_timeout(call, timeout: float, operation: str) -> Any:
    if not _repair_slots.acquire(blocking=False):
        raise _RepairBusyError(operation)
    outcome: dict[str, Any] = {}

    def _worker() -> None:
        try:
            outcome["value"] = call()
        except BaseException as exc:  # noqa: BLE001 -- 异常带回调用线程统一判定
            outcome["error"] = exc
        finally:
            # 超时被遗弃的线程会继续运行，直到自然结束才释放槽位，保证在途线程数有界。
            _repair_slots.release()

    worker = threading.Thread(target=_worker, name=f"json-repair-{operation}", daemon=True)
    try:
        worker.start()
    except BaseException:
        _repair_slots.release()
        raise
    worker.join(timeout)
    if worker.is_alive():
        raise _RepairTimeoutError(operation)
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


def _guarded_repair(
    *,
    operation: str,
    content: Any,
    call,
    failure: Any,
    max_chars: int | None,
    timeout: float | None,
) -> Any:
    if not isinstance(content, str):
        logger.warning(
            "[json_repair_guard] operation=%s skipped: unsupported input type=%s",
            operation,
            type(content).__name__,
        )
        return failure
    limit = _resolve_max_chars(max_chars)
    if len(content) > limit:
        logger.warning(
            "[json_repair_guard] operation=%s skipped: input_chars=%d exceeds max_chars=%d",
            operation,
            len(content),
            limit,
        )
        return failure
    budget = _resolve_timeout(timeout)
    try:
        return _run_with_timeout(call, budget, operation)
    except _RepairBusyError:
        logger.warning(
            "[json_repair_guard] operation=%s busy: in-flight repairs reached max_concurrency=%d",
            operation,
            MAX_CONCURRENT_REPAIRS,
        )
        return failure
    except _RepairTimeoutError:
        logger.warning(
            "[json_repair_guard] operation=%s timeout after %.3fs input_chars=%d",
            operation,
            budget,
            len(content),
        )
        return failure
    except Exception as exc:  # noqa: BLE001 -- 统一收敛为失败返回值，调用方无需再包 try
        logger.warning(
            "[json_repair_guard] operation=%s failed: %s",
            operation,
            type(exc).__name__,
        )
        return failure


def safe_repair_loads(
    content: Any,
    *,
    max_chars: int | None = None,
    timeout: float | None = None,
) -> Any:
    """``json_repair.loads`` 的安全包装；超限/超时/异常时返回 ``None``。"""
    return _guarded_repair(
        operation="loads",
        content=content,
        call=lambda: _load_json_repair().loads(content),
        failure=None,
        max_chars=max_chars,
        timeout=timeout,
    )


def safe_repair_json(
    content: Any,
    *,
    return_objects: bool = False,
    max_chars: int | None = None,
    timeout: float | None = None,
) -> Any:
    """``json_repair.repair_json`` 的安全包装。

    超限/超时/异常时：``return_objects=True`` 返回 ``None``，否则返回 ``""``。
    """
    return _guarded_repair(
        operation="repair_json",
        content=content,
        call=lambda: _load_json_repair().repair_json(content, return_objects=return_objects),
        failure=None if return_objects else "",
        max_chars=max_chars,
        timeout=timeout,
    )
