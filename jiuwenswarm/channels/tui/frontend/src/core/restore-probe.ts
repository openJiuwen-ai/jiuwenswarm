import { appendFileSync, existsSync, writeFileSync } from "node:fs";
import { monitorEventLoopDelay } from "node:perf_hooks";

/**
 * 历史恢复诊断探针（默认关闭，零行为影响）。
 *
 * TUI 独占 stdin/stdout，日志不能直接打印到终端，因此统一以 JSONL 落盘。
 * 两种启用方式，任一成立即启用：
 *   1) 环境变量 JIUWENSWARM_TUI_RESTORE_PROBE=<输出文件路径>
 *   2) 哨兵文件 /tmp/tui-restore-probe.ok 存在（输出到 /tmp/tui-restore-probe.jsonl）
 *
 * 方式 2 是给「TUI 由 launcher 拉起、shell 前缀环境变量传不到子进程」的场景。
 *
 * 目标是定位「末帧 → 下一批请求」之间 3~15s 的延迟到底发生在哪：
 * 同步渲染、同步写终端、apply 合并，还是事件循环被整段堵死。
 */

/** 哨兵文件：存在即启用，免去环境变量传递的麻烦。 */
export const RESTORE_PROBE_SENTINEL = "/tmp/tui-restore-probe.ok";
/** 哨兵模式下默认输出路径。 */
const DEFAULT_PROBE_OUTPUT = "/tmp/tui-restore-probe.jsonl";

const envPath = process.env.JIUWENSWARM_TUI_RESTORE_PROBE ?? "";
let targetPath = envPath;

if (targetPath.length === 0 && existsSync(RESTORE_PROBE_SENTINEL)) {
  targetPath = DEFAULT_PROBE_OUTPUT;
}

/** 探针是否启用。所有插桩点都先判这个标志，关闭时不留任何可观测副作用。 */
export const RESTORE_PROBE_ENABLED = targetPath.length > 0;

/** 只有超过该耗时的样本才落盘，避免高频路径本身把文件写爆。 */
const SLOW_THRESHOLD_MS = 20;

let writeFailed = false;
let initialized = false;

function writeLine(record: Record<string, unknown>): void {
  if (!RESTORE_PROBE_ENABLED || writeFailed) return;
  try {
    if (!initialized) {
      initialized = true;
      writeFileSync(targetPath, "");
    }
    appendFileSync(targetPath, `${JSON.stringify(record)}\n`);
  } catch {
    writeFailed = true;
  }
}

function nowMs(): number {
  return Math.round(performance.now() * 10) / 10;
}

/** 记录一条无条件样本。用于批次边界等低频事件。 */
export function probeMark(mark: string, fields?: Record<string, unknown>): void {
  if (!RESTORE_PROBE_ENABLED) return;
  writeLine({ t: nowMs(), mark, ...fields });
}

/** 只在耗时达到阈值时记一条。用于渲染、广播等高频路径。 */
export function probeSlow(mark: string, durationMs: number, fields?: Record<string, unknown>): void {
  if (!RESTORE_PROBE_ENABLED || durationMs < SLOW_THRESHOLD_MS) return;
  writeLine({ t: nowMs(), mark, ms: Math.round(durationMs * 10) / 10, ...fields });
}

/** 同步执行 fn 并返回 [结果, 耗时毫秒]，用于给已有代码段计时。 */
export function measure<T>(fn: () => T): [T, number] {
  const started = performance.now();
  const value = fn();
  return [value, performance.now() - started];
}

let loopHistogram: ReturnType<typeof monitorEventLoopDelay> | null = null;

/**
 * 采样事件循环延迟。若恢复期间的延迟取样出现几秒量级，就能直接判定
 * 「同步代码把主线程堵住了」，而不必再去怀疑网络或协议。
 */
export function startEventLoopWatch(intervalMs = 2000): void {
  if (!RESTORE_PROBE_ENABLED || loopHistogram) return;
  loopHistogram = monitorEventLoopDelay({ resolution: 1 });
  loopHistogram.enable();
  const timer = setInterval(() => {
    if (!loopHistogram) return;
    const maxMs = loopHistogram.max / 1_000_000;
    const p99Ms = loopHistogram.percentile(99) / 1_000_000;
    const meanMs = loopHistogram.mean / 1_000_000;
    // 只看有意义的抖动，避免空闲期的正常小值刷屏。
    if (maxMs >= SLOW_THRESHOLD_MS) {
      writeLine({
        t: nowMs(),
        mark: "event_loop",
        maxMs: Math.round(maxMs * 10) / 10,
        p99Ms: Math.round(p99Ms * 10) / 10,
        meanMs: Math.round(meanMs * 10) / 10,
      });
    }
    loopHistogram.reset();
  }, intervalMs);
  timer.unref?.();
}
