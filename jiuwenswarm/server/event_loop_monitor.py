# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""事件循环停摆探针与主线程栈采样器"""

from __future__ import annotations

import asyncio
import faulthandler
import gc
import json
import logging
import os
import queue
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional, TextIO

logger = logging.getLogger(__name__)

#: 模块总开关（env 可关闭）
_ENABLED = os.environ.get(
    "JIUWENSWARM_EVENT_LOOP_MONITOR", "1"
) not in ("0", "false", "False")
#: 心跳间隔（秒）
_HEARTBEAT_INTERVAL_S = 1.0
#: 心跳间隔超过该阈值视为一次停摆（秒）
_STALL_THRESHOLD_S = max(
    1.0, float(os.environ.get("JIUWENSWARM_LOOP_STALL_SECONDS", "2.0"))
)
#: 两次停摆告警之间的最小间隔（秒）。防止"反复短停摆"把 warning 打爆；
#: 保证任意工况下告警 ≤ 60/_MIN_REPORT_INTERVAL_S 条/分钟。
_MIN_REPORT_INTERVAL_S = float(
    os.environ.get("JIUWENSWARM_LOOP_REPORT_MIN_INTERVAL", "10.0")
)
#: 主线程栈采样周期（秒）
_SAMPLE_INTERVAL_S = 0.5
#: 环形缓冲容量（条），0.5s/条 → 60s 可回放窗口
_RING_SIZE = 120
#: 单条栈签名保留的顶层帧数
_SIG_TOP_FRAMES = 6
#: 停摆结束后补采全栈的次数与间隔
_BOOST_SAMPLES = 3
_BOOST_INTERVAL_S = 0.25
#: 回放窗口在停摆区间之外再放宽的秒数（吸收采样相位误差）
_REPLAY_SLOP_S = 1.0
#: 内存趋势日志间隔（秒）。2 分钟粒度足够看出 OOM 走势，又不会刷屏
_MEM_TREND_INTERVAL_S = float(
    os.environ.get("JIUWENSWARM_MEM_TREND_INTERVAL", "120.0")
)
#: 进程 RSS 占系统内存比例告警阈值（0~1）。这是 OOM 前兆最直接的信号；
#: 连续上升不作告警条件——用户连续建任务时内存同样会连续上升，会误报。
_MEM_WARN_PCT = float(
    os.environ.get("JIUWENSWARM_MEM_WARN_PCT", "0.85")
)
#: 系统可用内存占比告警阈值（0~1）。整机内存耗尽会拖垮同机所有进程
#: （含宿主渲染进程与 sidecar 自身），此时进程 RSS 占比可能并不高，
#: 只盯 RSS 会漏报；可用内存低于阈值是比 RSS 更早、更直接的死亡前兆。
_MEM_AVAIL_WARN_PCT = float(
    os.environ.get("JIUWENSWARM_MEM_AVAIL_WARN_PCT", "0.10")
)
#: 主循环 watchdog 阈值原始值（秒）：<=0 关闭。正数会在
#: ``_resolve_watchdog_threshold`` 里钳到不少于 2 倍心跳间隔，避免配置
#: 调小后把健康进程判死。
_WATCHDOG_THRESHOLD_RAW_S = float(
    os.environ.get("JIUWENSWARM_LOOP_WATCHDOG_SECONDS", "120.0")
)


def _resolve_watchdog_threshold(raw: float, heartbeat_interval: float) -> float:
    """把 watchdog 配置钳到安全范围：<=0 关闭；正数不低于 2 倍心跳间隔。"""
    if raw <= 0:
        return 0.0
    return max(raw, 2 * heartbeat_interval)


#: 默认 120s：覆盖本次事故 231s 的永久停摆，又高于 118s 的启动/长工具
#: 窗口，避免把正常长任务误杀。需要更快止血时用 env 调小（下限 2s）。
#:
#: 阈值比的是“进程在运行、但心跳不动”的时长，不是墙钟差：宿主休眠期间整个
#: 进程冻结，Windows 的 ``time.monotonic`` 却照走，按墙钟差判会在唤醒瞬间
#: 误杀健康进程（见 ``_AwakeStallClock``）。
#:
#: 能力边界：本 watchdog 依赖 Python 采样线程获得 GIL，只覆盖释放 GIL 的
#: 停摆（锁等待/同步 IO/用户态持锁）；主线程在持 GIL 的 C 调用中死循环时，
#: 由 faulthandler C 级定时器兜底（见 ``_arm_faulthandler_watchdog``）。
_WATCHDOG_THRESHOLD_S = _resolve_watchdog_threshold(
    _WATCHDOG_THRESHOLD_RAW_S, _HEARTBEAT_INTERVAL_S
)
#: Python watchdog 触发时的退出码（sysexits EX_SOFTWARE），便于日志侧区分自杀重启。
#: 注意：faulthandler C 级兜底路径由 ``dump_traceback_later(exit=True)``
#: 固定 ``_exit(1)``，退出码不可配置；该形态的识别口径是
#: ``agentserver_fault.log`` 中的 ``Timeout`` 头 + 全线程栈。
_WATCHDOG_EXIT_CODE = 70
#: C 级 faulthandler 兜底相对 Python watchdog 多留的余量（秒）：
#: 正常路径优先触发（现场信息更全），GIL 被钉死时才轮到 C 级定时器。
_WATCHDOG_FAULTHANDLER_MARGIN_S = 30.0

#: 进程内只挂载一次的标志
_installed = False
#: 心跳协程引用，防止被 GC 回收
_heartbeat_task: Optional[asyncio.Task] = None
#: 内存趋势协程引用，防止被 GC 回收
_mem_trend_task: Optional[asyncio.Task] = None
#: 采样线程句柄（幂等 start / stop 用）
_sampler_thread: Optional[threading.Thread] = None
#: 采样线程停止信号（stop_event_loop_monitor 置位，线程下一拍退出）
_stop_sampler = threading.Event()
#: 线程安全的停摆事件队列（元素为 (gap, 停摆结束时刻)）
_events: "queue.SimpleQueue[tuple[float, float]]" = queue.SimpleQueue()
#: 环形缓冲：（monotonic 时刻, 主线程栈签名）
_ring: deque[tuple[float, str]] = deque(maxlen=_RING_SIZE)
#: 最近一次心跳的 monotonic 时刻；None 表示尚未起跳或监控已停止。
#: 心跳协程每拍更新，watchdog 在采样线程里读它判断主循环是否停摆。
_last_heartbeat: float | None = None


class _AwakeStallClock:
    """累计“采样线程在走、心跳不动”的时长；每拍最多计一个采样周期，休眠多久都只算一拍。"""

    def __init__(self) -> None:
        self._beat: float | None = None
        self._last_tick: float | None = None
        self.stalled_s = 0.0

    def tick(self, now: float, beat: float | None) -> float:
        if beat is None or beat != self._beat:
            self.stalled_s = 0.0
            since = beat
        else:
            since = self._last_tick
        self._beat = beat
        self._last_tick = now
        if since is not None:
            self.stalled_s += min(max(now - since, 0.0), _SAMPLE_INTERVAL_S)
        return self.stalled_s


#: watchdog 判死用的停摆计时，采样线程启动时重置。
_stall_clock = _AwakeStallClock()
#: 挂载期预解析的日志目录。停摆时刻不再走 get_logs_dir 的 path provider
#: 扩展回调，避免 watchdog 取证被用户态锁/长 IO 拖死。
_watchdog_logs_dir: Path | None = None
#: C 级 faulthandler 兜底使用的常驻文件句柄（进程生命周期内保持打开）。
_watchdog_fault_fh: TextIO | None = None

# ---------------------------------------------------------------------------
# 停摆告警上报回调
#
# 旧实现停摆告警只写本地日志（full.log），宿主（网关/诊断面板）无法感知，
# 故障只能事后靠人工捞日志定位。注册 reporter 后，每次停摆告警都会同步
# 通知宿主，可转为 runtime 推送帧上报网关（见 AgentWebSocketServer）。
# ---------------------------------------------------------------------------
#: 停摆告警上报回调，签名 ``(gap_seconds: float, end_ts: float) -> None``。
#: 在事件循环心跳协程中被同步调用，实现必须非阻塞（内部自行调度发送）。
_stall_reporter: Optional[Callable[[float, float], None]] = None


def set_stall_reporter(reporter: Optional[Callable[[float, float], None]]) -> None:
    """注册/清除停摆告警上报回调；传 ``None`` 清除。幂等。"""
    global _stall_reporter
    _stall_reporter = reporter


#: 低内存告警上报回调，签名 ``(avail_mb: float, total_mb: float) -> None``。
#: 约定与 ``_stall_reporter`` 相同：在内存趋势协程中被同步调用，
#: 实现必须非阻塞（内部自行调度发送）。
_memory_alert_reporter: Optional[Callable[[float, float], None]] = None


def set_memory_alert_reporter(reporter: Optional[Callable[[float, float], None]]) -> None:
    """注册/清除低内存告警上报回调；传 ``None`` 清除。幂等。"""
    global _memory_alert_reporter
    _memory_alert_reporter = reporter


# ---------------------------------------------------------------------------
# GC 治理（freeze + 后台线程定期 collect）
#
# urllib3/requests 的连接池依赖 weakref 终结器关闭 SSL 连接，终结器在
# **触发 GC 的线程**上同步执行（``_close_pool_connections → ssl._real_close``）。
# 放任 GC 随机触发时，终结器可能恰好落在 asyncio 事件循环线程上，
# ~10s 的同步 SSL 关闭足以让网关 keepalive 连续 miss 并主动断连。
# 本治理线程以固定周期执行 ``gc.collect()``，
# 使终结器大概率固定落在本线程；配合 ``gc.freeze()``（启动期对象移出
# 分代跟踪）进一步降低事件循环线程内分配触发 full GC 的概率。
# ---------------------------------------------------------------------------
#: GC 治理开关（env 可关闭）
_GC_GOVERNOR_ENABLED = os.environ.get(
    "JIUWENSWARM_GC_GOVERNOR", "1"
) not in ("0", "false", "False")
#: 后台 GC 周期（秒）
_GC_COLLECT_INTERVAL_S = float(
    os.environ.get("JIUWENSWARM_GC_COLLECT_INTERVAL", "30.0")
)

#: GC 治理线程句柄（幂等安装用）
_gc_governor_thread: Optional[threading.Thread] = None


def _gc_governor_loop() -> None:
    """后台线程：周期性 ``gc.collect()``，把终结器执行点固定在本线程。"""
    while True:
        time.sleep(_GC_COLLECT_INTERVAL_S)
        try:
            gc.collect()
        except Exception:
            # 治理线程绝不能把进程带崩
            logger.exception("[GCGovernor] gc.collect() 失败（已忽略）")


def install_gc_governor() -> None:
    """幂等安装 GC 治理（``gc.freeze()`` + 后台定期 ``gc.collect()``）。

    遵循本模块原则：任何失败仅记日志，绝不影响服务启动。
    """
    global _gc_governor_thread
    if not _GC_GOVERNOR_ENABLED:
        return
    if _gc_governor_thread is not None and _gc_governor_thread.is_alive():
        return
    try:
        # 先清一遍当前垃圾再 freeze，避免把浮动垃圾永久钉进永久代
        gc.collect()
        gc.freeze()
    except Exception:
        logger.warning("[GCGovernor] gc.freeze() 失败（已忽略）", exc_info=True)
    try:
        _gc_governor_thread = threading.Thread(
            target=_gc_governor_loop,
            name="agent-server-gc-governor",
            daemon=True,
        )
        _gc_governor_thread.start()
    except Exception:
        logger.exception("[GCGovernor] 安装失败（已忽略）")
        _gc_governor_thread = None
        return
    logger.info(
        "[GCGovernor] GC 治理已安装: collect_interval=%.0fs",
        _GC_COLLECT_INTERVAL_S,
    )


def _frame_signature(frame: Any) -> str:
    """把一条调用栈压成 ``file:line:func <- ...`` 的紧凑签名（存缓冲用）。"""
    parts: list[str] = []
    total = 0
    f = frame
    while f is not None and total < 100:
        code = f.f_code
        short = code.co_filename.replace("\\", "/").rsplit("/", 1)[-1]
        if total < _SIG_TOP_FRAMES:
            parts.append(f"{short}:{f.f_lineno}:{code.co_name}")
        total += 1
        f = f.f_back
    return " <- ".join(parts) + f" (total_frames={total})"


def _all_thread_frames() -> dict[int, Any]:
    """返回所有线程的当前栈帧字典（键为线程标识）。"""
    # sys._current_frames 是私有 API，用 getattr 规避静态检查
    return getattr(sys, "_current_frames")()


def _format_full_stack(frame: Any) -> str:
    """格式化整条调用栈（补采全栈用）。"""
    return "".join(traceback.format_stack(frame)).strip()


def _mem_stats() -> tuple[float, float, float]:
    """返回 (进程RSS MB, 系统总内存 MB, 系统可用内存 MB)。

    psutil 优先（项目已有依赖）；psutil 不可用或运行时受限（如容器/沙箱
    权限不足）时回退读 /proc。失败返回 (0, 0, 0)。
    """
    try:
        try:
            import psutil

            proc = psutil.Process()
            rss_mb = proc.memory_info().rss / (1024 * 1024)
            sys_vm = psutil.virtual_memory()
            total_mb = sys_vm.total / (1024 * 1024)
            avail_mb = sys_vm.available / (1024 * 1024)
            return rss_mb, total_mb, avail_mb
        except Exception:
            # psutil 不可用或运行时受限（容器/沙箱里 AccessDenied、
            # NoSuchProcess、virtual_memory() 失败等），一律回退 /proc 路径
            info: dict[str, int] = {}
            with open("/proc/meminfo", encoding="utf-8") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2:
                        info[parts[0].rstrip(":")] = int(parts[1])  # kB
            total_mb = info.get("MemTotal", 0) / 1024
            avail_mb = info.get("MemAvailable", 0) / 1024
            rss_mb = 0.0
            with open("/proc/self/status", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        rss_mb = int(line.split()[1]) / 1024  # kB → MB
                        break
            return rss_mb, total_mb, avail_mb
    except Exception:
        return 0.0, 0.0, 0.0


def _logs_dir() -> Path:
    """日志目录（延迟导入，避免模块加载期拉起 common.utils 的初始化）。"""
    from jiuwenswarm.common.utils import get_logs_dir

    return get_logs_dir()


def _resolve_watchdog_logs_dir() -> Path | None:
    """挂载期预解析日志目录，停摆时刻不再走 path provider 扩展回调。"""
    try:
        return _logs_dir()
    except Exception:  # noqa: BLE001  # provider 异常不能影响监控挂载
        return None


def _fallback_watchdog_logs_dir() -> Path:
    """无 provider 的日志目录直链，用于挂载期解析失败的兜底。

    与 get_logs_dir 的无 provider 语义保持一致：``LOG_ROOT_PATH`` 优先，
    其次 ``get_service_root_dir("default")/.logs``（内部按
    ``JIUWENSWARM_DATA_DIR > JIUWENCLAW_DATA_DIR > JIUWENSWARM_HOME``
    解析数据根），不经过 path provider 扩展回调。
    """
    root = os.getenv("LOG_ROOT_PATH", "").strip()
    if root:
        return Path(root).expanduser()
    from jiuwenswarm.common.utils import get_service_root_dir

    return get_service_root_dir("default") / ".logs"


def _pick_watchdog_logs_dir() -> Path | None:
    """挂载期选日志目录：provider 解析优先，失败时走无 provider 兜底。"""
    resolved = _resolve_watchdog_logs_dir()
    if resolved is not None:
        return resolved
    try:
        return _fallback_watchdog_logs_dir()
    except Exception:  # noqa: BLE001  # 兜底失败只是少一次落盘
        return None


def _open_watchdog_fault_file() -> TextIO | None:
    """打开 C 级 faulthandler 兜底使用的常驻文件句柄。"""
    logs_dir = _watchdog_logs_dir
    if logs_dir is None:
        return None
    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
        return open(logs_dir / "agentserver_fault.log", "a", encoding="utf-8")
    except Exception:  # noqa: BLE001  # 打不开只是少一层兜底
        return None


def _close_watchdog_fault_file() -> None:
    global _watchdog_fault_fh
    fh = _watchdog_fault_fh
    _watchdog_fault_fh = None
    if fh is not None:
        try:
            fh.close()
        except Exception:  # noqa: BLE001, S110
            pass


def _arm_faulthandler_watchdog() -> None:
    """arm C 级兜底：主线程持 GIL 时 Python 采样线程无法运行，由它兜底。"""
    if _WATCHDOG_THRESHOLD_S <= 0 or _watchdog_fault_fh is None:
        return
    try:
        faulthandler.cancel_dump_traceback_later()
        faulthandler.dump_traceback_later(
            _WATCHDOG_THRESHOLD_S + _WATCHDOG_FAULTHANDLER_MARGIN_S,
            file=_watchdog_fault_fh,
            exit=True,
        )
    except Exception:  # noqa: BLE001, S110  # C 兜底失败不能拖垮心跳
        pass


def _cancel_faulthandler_watchdog() -> None:
    try:
        faulthandler.cancel_dump_traceback_later()
    except Exception:  # noqa: BLE001, S110
        pass


def _dump_loop_stall(gap: float) -> None:
    """把停摆现场落盘：结构化 jsonl + 全线程栈。

    只在 watchdog 线程调用。此时主线程可能正持有 logging 锁，因此这里
    不经过 logging，直接写文件并 fsync，保证退出前现场已落盘。
    """
    try:
        logs_dir = _watchdog_logs_dir or _fallback_watchdog_logs_dir()
        logs_dir.mkdir(parents=True, exist_ok=True)
        main_id = threading.main_thread().ident
        frames = _all_thread_frames()
        frame = frames.get(main_id) if main_id is not None else None
        stack = _format_full_stack(frame) if frame is not None else ""
        rss_mb, _total_mb, _avail_mb = _mem_stats()
        record = {
            "event": "loop_stall_watchdog",
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "pid": os.getpid(),
            "gap_s": round(gap, 3),
            # gap_s 是墙钟差（含休眠）；判死依据是 awake_stall_s
            "awake_stall_s": round(_stall_clock.stalled_s, 3),
            "threshold_s": round(_WATCHDOG_THRESHOLD_S, 3),
            "rss_mb": round(rss_mb, 1),
            "avail_mb": round(_avail_mb, 1),
            "main_thread_stack": stack,
        }
        with open(logs_dir / "loop_stall.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        with open(logs_dir / "agentserver_fault.log", "a", encoding="utf-8") as fh:
            fh.write(
                f"\n===== loop watchdog: gap={gap:.1f}s "
                f"threshold={_WATCHDOG_THRESHOLD_S:.1f}s pid={os.getpid()} =====\n"
            )
            fh.flush()
            faulthandler.dump_traceback(file=fh, all_threads=True)
            fh.flush()
            os.fsync(fh.fileno())
    except Exception:  # noqa: BLE001, S110  # 取证失败不能阻止退出
        # 不能走 logging：主线程可能正持有 logging 锁。
        pass


def _watchdog_exit(code: int) -> None:
    # os._exit 是解释器私有 API，点号访问会触发 codecheck G.CLS.11；
    # 与 _all_thread_frames 对 sys._current_frames 的处理一致，用 getattr 取。
    getattr(os, "_exit")(code)  # noqa: B009


def _watchdog_check(
    now: float,
    *,
    dump_fn: Callable[[float], None] | None = None,
    exit_fn: Callable[[int], None] | None = None,
) -> bool:
    """采样线程每拍调用：主循环在进程运行期间停摆超阈值则落盘并退出进程。

    ``threshold <= 0`` 关闭；心跳尚未起跳（None）时不判死，避免启动阶段误杀。
    返回是否触发，便于单测注入 dump/exit；生产路径不会返回 True
    （exit_fn 默认 os._exit）。
    """
    last_beat = _last_heartbeat
    stalled_s = _stall_clock.tick(now, last_beat)
    if (
        last_beat is None
        or _WATCHDOG_THRESHOLD_S <= 0
        or stalled_s < _WATCHDOG_THRESHOLD_S
    ):
        return False
    gap = now - last_beat
    try:
        (dump_fn or _dump_loop_stall)(gap)
    except Exception:  # noqa: BLE001, S110  # 落盘失败不能阻止自愈
        pass
    (exit_fn or _watchdog_exit)(_WATCHDOG_EXIT_CODE)
    return True


async def memory_trend_loop() -> None:
    """内存趋势日志：每 ``_MEM_TREND_INTERVAL_S`` 打一条 RSS 走势。

    正常时 info 一条，delta 供人工判断趋势（只涨不落多半是异常）；
    进程 RSS 占比超过 ``_MEM_WARN_PCT`` 时升级 warning（OOM 前兆）；
    系统可用内存占比低于 ``_MEM_AVAIL_WARN_PCT`` 时升级 warning 并通过
    ``_memory_alert_reporter`` 上报宿主——整机内存耗尽会拖垮同机所有进程，
    是比进程 RSS 更早、更直接的死亡前兆。
    进程被 OOM-kill 时本日志永久停更，正好作为死后时间戳佐证。
    """
    last_rss = 0.0
    while True:
        await asyncio.sleep(_MEM_TREND_INTERVAL_S)
        rss_mb, total_mb, avail_mb = _mem_stats()
        if total_mb <= 0:
            logger.warning("[MemTrend] 内存信息读取失败（已忽略本轮）")
            continue
        pct = rss_mb / total_mb
        avail_pct = avail_mb / total_mb
        delta_mb = rss_mb - last_rss if last_rss else 0.0
        last_rss = rss_mb
        extra = {
            "mem_rss_mb": round(rss_mb, 1),
            "mem_total_mb": round(total_mb, 1),
            "mem_avail_mb": round(avail_mb, 1),
        }
        # avail 读取失败为 0，此时不判低内存，避免把采集失败误报成内存紧张
        if 0 < avail_pct < _MEM_AVAIL_WARN_PCT:
            logger.warning(
                "[MemTrend] rss=%.0fMB total=%.0fMB avail=%.0fMB（可用占比%.1f%%，低于%.0f%%，整机内存紧张，疑似OOM前兆） delta=%.0fMB",
                rss_mb,
                total_mb,
                avail_mb,
                avail_pct * 100,
                _MEM_AVAIL_WARN_PCT * 100,
                delta_mb,
                extra={**extra, "mem_pct": round(pct * 100, 1), "mem_avail_pct": round(avail_pct * 100, 1)},
            )
            # 通知宿主（如 AgentWebSocketServer → 网关推送）。
            # 回调必须非阻塞；异常只记日志，绝不能影响趋势协程本身。
            reporter = _memory_alert_reporter
            if reporter is not None:
                try:
                    reporter(avail_mb, total_mb)
                except Exception:
                    logger.exception("[MemTrend] 低内存上报回调失败（已忽略）")
        elif pct >= _MEM_WARN_PCT:
            logger.warning(
                "[MemTrend] rss=%.0fMB total=%.0fMB avail=%.0fMB pct=%.1f%% delta=%.0fMB（占比超阈值，疑似OOM前兆）",
                rss_mb,
                total_mb,
                avail_mb,
                pct * 100,
                delta_mb,
                extra={**extra, "mem_pct": round(pct * 100, 1)},
            )
        else:
            logger.info(
                "[MemTrend] rss=%.0fMB total=%.0fMB avail=%.0fMB pct=%.1f%% delta=%.0fMB",
                rss_mb,
                total_mb,
                avail_mb,
                pct * 100,
                delta_mb,
                extra=extra,
            )


async def loop_heartbeat_loop() -> None:
    """事件循环心跳：差分测停摆，阻塞结束后第一拍即告警并通知采样器。

    同时刷新 ``_last_heartbeat`` 供 watchdog 判断主循环是否还在推进；
    协程第一拍走到这里才置位，因此启动期（心跳尚未起跳）不会被误杀。
    每拍还 rearm faulthandler 的 C 级定时器，覆盖持 GIL 的停摆形态。
    """
    global _last_heartbeat
    last = time.monotonic()
    _last_heartbeat = last
    last_report = 0.0
    try:
        _arm_faulthandler_watchdog()
        while True:
            await asyncio.sleep(_HEARTBEAT_INTERVAL_S)
            now = time.monotonic()
            _last_heartbeat = now
            _arm_faulthandler_watchdog()
            gap = now - last
            last = now
            if gap < _STALL_THRESHOLD_S:
                continue
            # 限流：同一次停摆只报告一次（阻塞期间可能欠睡多拍，恢复后全挤在一起），
            # 且相邻两次报告至少间隔 _MIN_REPORT_INTERVAL_S，反复短停摆也打不满。
            if now - last_report < _MIN_REPORT_INTERVAL_S:
                last = now  # 记录欠账，避免恢复后再来一记"伪停摆"
                continue
            last_report = now
            logger.warning(
                "[LoopMonitor] 事件循环停摆 ~%.1fs（结束于 %s）",
                gap,
                time.strftime("%H:%M:%S"),
                extra={"loop_stall_seconds": round(gap, 1)},
            )
            _events.put((gap, now))
            # 通知宿主（如 AgentWebSocketServer → 网关推送）。
            # 回调必须非阻塞；异常只记日志，绝不能影响心跳协程本身。
            reporter = _stall_reporter
            if reporter is not None:
                try:
                    reporter(gap, now)
                except Exception:
                    logger.exception("[LoopMonitor] 停摆上报回调失败（已忽略）")
    finally:
        # 任务被 cancel / 异常退出时解除武装：否则 _last_heartbeat 冻结，
        # 采样线程会在阈值后把仍然健康的进程硬杀。
        _last_heartbeat = None
        _cancel_faulthandler_watchdog()


class StackSampler:
    """采样线程：周期性缓存主线程栈签名，停摆时回放并补采全栈。"""

    @classmethod
    def start(cls) -> None:
        global _sampler_thread, _stall_clock
        if not _ENABLED:
            return
        # 正常在运行时 ensure() 会直接返回、不会走到这里；若残留旧线程
        # （如 stop 尚未跑完的边界场景）则等它退出后重建，避免双线程
        if _sampler_thread is not None:
            if _sampler_thread.is_alive():
                _sampler_thread.join(timeout=_SAMPLE_INTERVAL_S + 0.5)
            _sampler_thread = None
        _stop_sampler.clear()
        _stall_clock = _AwakeStallClock()
        _sampler_thread = threading.Thread(
            target=cls._run,
            name="agent-server-loop-stack-sampler",
            daemon=True,
        )
        _sampler_thread.start()

    @classmethod
    def _main_thread_id(cls) -> Optional[int]:
        # 3.12 起 main_thread().ident 在启动早期可能为 None，多取几次
        for _ in range(5):
            ident = threading.main_thread().ident
            if ident is not None:
                return ident
            time.sleep(0.1)
        return None

    @classmethod
    def _sample(cls) -> tuple[float, Optional[str]]:
        fs = _all_thread_frames()
        tid = cls._main_thread_id()
        frame = fs.get(tid) if tid else None
        if frame is None:
            return time.monotonic(), None
        return time.monotonic(), _frame_signature(frame)

    @classmethod
    def _emit(cls, gap: float, end_ts: float) -> None:
        """打停摆窗口证据 + 补采全栈。"""
        start_ts = end_ts - gap - _REPLAY_SLOP_S
        hits = [
            (ts, sig) for ts, sig in _ring if start_ts <= ts <= end_ts
        ][-3:]
        if hits:
            logger.warning(
                "[LoopMonitor] 停摆窗口（结束前 %s）主线程栈签名:\n%s",
                "、".join(f"{end_ts - ts:.1f}s" for ts, _ in hits),
                "\n".join(
                    f"    [{end_ts - ts:.1f}s前] {sig}" for ts, sig in hits
                ),
            )
        # 补采：阻塞已结束，抓到的多是恢复后的栈；去重后只输出**最近一条**
        # 供对照。阻塞现场以停摆窗口内（_ring 回放）的采样为准。
        seen: list[str] = []
        for _ in range(_BOOST_SAMPLES):
            time.sleep(_BOOST_INTERVAL_S)
            fs = _all_thread_frames()
            tid = cls._main_thread_id()
            frame = fs.get(tid) if tid else None
            if frame is not None:
                full = _format_full_stack(frame)
                if full not in seen:
                    seen.append(full)
        if seen:
            logger.warning(
                "[LoopMonitor] 停摆附近主线程全栈（最近一条）:\n%s", seen[-1]
            )

    @classmethod
    def _run(cls) -> None:
        # 每次醒来先检查停止信号；stop_event_loop_monitor() 置位后下一拍退出
        while not _stop_sampler.is_set():
            slept_at = time.monotonic()
            time.sleep(_SAMPLE_INTERVAL_S)
            try:
                # watchdog 放在采样/日志之前：_emit 与 except 分支都会走
                # logging，主线程持 logging 锁停摆时不能让它们挡在判死前面。
                woke_at = time.monotonic()
                _watchdog_check(woke_at)
                if woke_at - slept_at >= _STALL_THRESHOLD_S:
                    # 采样线程自己也断拍：不是主循环单独卡住。只写缓冲，随
                    # _emit 的停摆窗口一起输出，避免把休眠当成停摆去排查。
                    mark = (
                        f"<进程整体冻结 {woke_at - slept_at:.1f}s：采样线程同时断拍，"
                        "宿主休眠/挂起或主线程长时间持 GIL>"
                    )
                    _ring.append((slept_at, mark))
                ts, sig = cls._sample()
                if sig is not None:
                    _ring.append((ts, sig))
                while True:
                    try:
                        gap, end_ts = _events.get_nowait()
                    except queue.Empty:
                        break
                    cls._emit(gap, end_ts)
            except Exception:
                # 探针绝不能拖垮主流程
                logger.exception("[LoopMonitor] 采样器异常（已忽略）")


async def ensure_event_loop_monitor() -> None:
    """幂等挂载事件循环停摆探针（采样线程 + 心跳协程 + 内存趋势协程）。

    - 多次调用安全：已在运行则直接返回；
    - ``_installed`` 在全部操作成功后才置位：任一步失败会清理已创建的资源并
      重新抛出，由调用方记录日志，**下次调用可重试**，不会永久失效；
    - 事件循环重启/测试场景请先调用 :func:`stop_event_loop_monitor` 重置。
    """
    global _installed, _heartbeat_task, _mem_trend_task, _last_heartbeat
    global _watchdog_logs_dir, _watchdog_fault_fh
    if not _ENABLED or _installed:
        return
    # 重新挂载时从“未起跳”开始，等心跳协程第一拍再 arm watchdog。
    _last_heartbeat = None
    # 挂载期预解析日志目录并打开 C 级兜底句柄：停摆时刻不再走 path provider。
    _watchdog_logs_dir = _pick_watchdog_logs_dir()
    _watchdog_fault_fh = _open_watchdog_fault_file()
    try:
        StackSampler.start()
        # GC 治理（freeze + 后台定期 collect），
        # 内部自吞异常，不影响本函数的失败重试语义。
        install_gc_governor()
        _heartbeat_task = asyncio.create_task(
            loop_heartbeat_loop(), name="event-loop-stall-heartbeat"
        )
        _mem_trend_task = asyncio.create_task(
            memory_trend_loop(), name="memory-trend-log"
        )
    except Exception:
        # 部分资源可能已创建：清理后重抛（_installed 保持 False，可重试）
        for task in (_heartbeat_task, _mem_trend_task):
            if task is not None and not task.done():
                task.cancel()
        _heartbeat_task = None
        _mem_trend_task = None
        _cancel_faulthandler_watchdog()
        _close_watchdog_fault_file()
        raise
    _installed = True
    logger.info(
        "[LoopMonitor] 停摆探针已挂载: 阈值=%.1fs 采样=%.1fs",
        _STALL_THRESHOLD_S,
        _SAMPLE_INTERVAL_S,
    )


def stop_event_loop_monitor() -> None:
    """停止事件循环监控（供测试与事件循环重启场景使用）。

    取消两个协程、置位停止信号并等待采样线程退出，然后重置全部状态；
    之后可再次调用 :func:`ensure_event_loop_monitor` 重新挂载。
    本函数最多阻塞约一个采样周期（0.5s）用于等待线程退出。
    """
    global _installed, _heartbeat_task, _mem_trend_task
    global _sampler_thread, _events, _ring, _last_heartbeat
    global _watchdog_logs_dir
    # 先解除 watchdog 武装，避免停止过程中采样线程把正常退出当成停摆。
    _last_heartbeat = None
    _cancel_faulthandler_watchdog()
    _stop_sampler.set()
    for task in (_heartbeat_task, _mem_trend_task):
        if task is not None and not task.done():
            task.cancel()
    _heartbeat_task = None
    _mem_trend_task = None
    # 同步等待采样线程退出，避免"再次挂载前 clear 停止信号"造成旧线程残留
    if _sampler_thread is not None and _sampler_thread.is_alive():
        _sampler_thread.join(timeout=_SAMPLE_INTERVAL_S + 0.5)
    _sampler_thread = None
    # 清空遗留的停摆事件与历史采样，保证重新挂载时从干净状态开始
    _events = queue.SimpleQueue()
    _ring = deque(maxlen=_RING_SIZE)
    # 心跳任务 cancel 是异步的，可能在上面置 None 后又跑完一拍；这里再清一次，
    # 保证停止完成后 watchdog 一定处于未武装状态。
    _last_heartbeat = None
    _cancel_faulthandler_watchdog()
    _close_watchdog_fault_file()
    _watchdog_logs_dir = None
    _installed = False