import { randomUUID } from "node:crypto";
import { addError, addInfo } from "../helpers.js";
import { CommandKind, type CommandContext, type SlashCommand } from "../types.js";

interface RnsTurn {
  k: number;
  event_id: string;
  label: string;
  content_preview: string;
}

interface RnsProtocol {
  rns_protocol: 1;
}

interface RnsListPayload extends RnsProtocol {
  turns: RnsTurn[];
  snapshot: string;
  pending_restore?: unknown;
  pending_external_restore?: unknown;
  last_restore_id?: string;
  active_restore_id?: string;
}

interface RnsRestorePayload {
  k: number;
  terminated_tasks: number;
  notice?: string;
  remaining_turns?: number | null;
  session_id: string;
}

interface RnsPendingOperation extends RnsProtocol {
  state: "pending";
  operation_id: string;
}

interface RnsCompletedOperation extends RnsProtocol, RnsRestorePayload {
  state: "completed";
  operation_id: string;
}

interface RnsTerminalOperation extends RnsProtocol {
  state: "failed" | "interrupted";
  operation_id: string;
  message: string;
}

type RnsOperation = RnsPendingOperation | RnsCompletedOperation | RnsTerminalOperation;

const RESTORE_LABEL = "恢复文件";
const LAST_RESTORE = "查看上次恢复结果";
const RPC_TIMEOUT_MS = 30_000;
const RESTORE_WAIT_MS = 180_000;
const STATUS_INTERVAL_MS = 1_000;
const STATUS_TIMEOUT_MS = 5_000;

async function requestRns<T extends RnsProtocol>(
  ctx: CommandContext,
  method: "rns.list" | "rns.restore" | "rns.status",
  params: Record<string, unknown>,
  timeoutMs = RPC_TIMEOUT_MS,
): Promise<T> {
  const response = await ctx.request<T>(method, { ...params, session_id: ctx.sessionId }, timeoutMs);
  if (response?.rns_protocol !== 1) {
    throw new Error("当前服务端不支持此版本的 RNS 操作。");
  }
  return response;
}

function isStatusTransportError(error: unknown): boolean {
  // WsClient reports transport failures as plain Error instances.
  return error instanceof Error && (
    error.message === "socket not connected: rns.status" ||
    error.message === "request timeout: rns.status" ||
    error.message === "disconnected"
  );
}

async function waitForRestore(ctx: CommandContext, operationId: string, expectedK?: number): Promise<void> {
  const deadline = Date.now() + RESTORE_WAIT_MS;
  for (let remaining = RESTORE_WAIT_MS; remaining > 0; remaining = deadline - Date.now()) {
    if (ctx.isInterruptRequested()) {
      throw new Error("已中断恢复状态查询。");
    }
    const result = await requestRns<RnsOperation>(
      ctx,
      "rns.status",
      { operation_id: operationId },
      Math.min(STATUS_TIMEOUT_MS, remaining),
    ).catch((error: unknown) => {
      if (ctx.isInterruptRequested()) throw new Error("已中断恢复状态查询。");
      if (!isStatusTransportError(error)) throw error;
      return undefined;
    });
    if (result && result.operation_id !== operationId) {
      throw new Error("服务端返回了不匹配的恢复请求。");
    }
    if (result?.state === "completed") {
      if (
        result.session_id !== ctx.sessionId ||
        !Number.isSafeInteger(result.k) || result.k < 1 ||
        (expectedK !== undefined && result.k !== expectedK) ||
        !Number.isSafeInteger(result.terminated_tasks) || result.terminated_tasks < 0
      ) {
        throw new Error("服务端返回了无效的恢复结果。");
      }
      let message = `RNS 已恢复最近 ${result.k} 轮的文件变更。\n对话记录保留，请重新读取文件确认当前内容。`;
      if (typeof result.remaining_turns === "number") message += `\n剩余 RNS 回滚点：${result.remaining_turns}`;
      if (result.terminated_tasks > 0) message += `\n已停止 ${result.terminated_tasks} 个受管后台任务。`;
      if (typeof result.notice === "string" && result.notice.trim()) message += `\n${result.notice.trim()}`;
      ctx.addItem(addInfo(ctx.sessionId, message, "r"));
      return;
    }
    if (result?.state === "failed" || result?.state === "interrupted") {
      const summary = result.state === "failed"
        ? "RNS 恢复失败。"
        : "RNS 恢复已中断。请使用 /rns 查看当前回滚点。";
      const message = typeof result.message === "string" ? result.message.trim() : "";
      ctx.addItem(addError(ctx.sessionId, message ? `${summary}\n${message}` : summary));
      return;
    }
    if (result && result.state !== "pending") {
      throw new Error("服务端返回了无效的恢复状态。");
    }
    const delay = Math.min(STATUS_INTERVAL_MS, deadline - Date.now());
    if (delay > 0) await new Promise((resolve) => setTimeout(resolve, delay));
  }
  throw new Error("等待 RNS 恢复结果超时。");
}

function preview(turn: RnsTurn): string {
  const raw = (turn.content_preview || turn.label || "RNS 检查点").replace(/[\r\n]+/g, " ").trim();
  const chars = Array.from(raw);
  return chars.length > 60 ? chars.slice(0, 60).join("") + "…" : raw;
}

async function executeRns(ctx: CommandContext, rawArgs: string): Promise<void> {
  if (rawArgs.trim()) {
    ctx.addItem(addError(ctx.sessionId, "用法：/rns"));
    return;
  }
  if (ctx.isProcessing) {
    ctx.addItem(addError(ctx.sessionId, "当前会话正在执行任务，请先停止或等待完成，再使用 RNS。"));
    return;
  }

  let checkingRestore = false;
  try {
    const payload = await requestRns<RnsListPayload>(ctx, "rns.list", {});
    if (!Array.isArray(payload.turns) || typeof payload.snapshot !== "string") {
      throw new Error("服务端返回了无效的 RNS 回滚点列表。");
    }
    if (payload.active_restore_id !== undefined) {
      if (typeof payload.active_restore_id !== "string" || !payload.active_restore_id.trim()) {
        throw new Error("服务端返回了无效的 RNS 恢复请求标识。");
      }
      checkingRestore = true;
      ctx.clearInterruptRequested();
      ctx.addItem(addInfo(ctx.sessionId, "正在查询上次提交的 RNS 恢复。", "r"));
      await waitForRestore(ctx, payload.active_restore_id);
      return;
    }
    const hasUnfinishedRestore = payload.pending_restore || payload.pending_external_restore;
    const turns = hasUnfinishedRestore ? [] : payload.turns;
    if (hasUnfinishedRestore) {
      ctx.addItem(addInfo(ctx.sessionId, "存在未完成的 AgentNS 恢复，暂时无法启动新的恢复。", "r"));
    }
    const options = [
      { label: "current", description: "保持当前状态（不恢复文件）" },
      ...turns.map((turn) => ({ label: String(turn.k), description: preview(turn) })),
    ];
    const lastRestore = payload.last_restore_id;
    if (typeof lastRestore === "string" && lastRestore.trim()) {
      options.push({ label: LAST_RESTORE, description: "查询状态，不会再次执行恢复" });
    }
    const selection = await ctx.askQuestions([{
      header: "RNS 回滚点",
      question: "选择文件恢复点（1=最近一轮）",
      options,
    }], "rns_select");
    const selectedOption = selection[0]?.selected_options?.[0] || selection[0]?.custom_input;
    if (!selectedOption || selectedOption === "current") {
      ctx.addItem(addInfo(ctx.sessionId, "已取消 RNS 恢复，保持当前状态。", "c"));
      return;
    }
    if (selectedOption === LAST_RESTORE && lastRestore) {
      checkingRestore = true;
      ctx.clearInterruptRequested();
      await waitForRestore(ctx, lastRestore);
      return;
    }
    const selected = turns.find((turn) => String(turn.k) === selectedOption);
    if (!selected) {
      ctx.addItem(addError(ctx.sessionId, "回滚编号无效，请重新使用 /rns 选择。"));
      return;
    }
    const confirmation = await ctx.askQuestions([{
      header: "确认 RNS 恢复",
      question: `恢复最近 ${selected.k} 轮的文件变更？\n${preview(selected)}\n对话记录保留；同一会话的受管后台任务会停止。`,
      options: [
        { label: "取消", description: "保持当前状态" },
        { label: RESTORE_LABEL, description: "直接调用 RNS 恢复文件，保留对话记录" },
      ],
    }], "rns_confirm");
    if (confirmation[0]?.selected_options?.[0] !== RESTORE_LABEL) {
      ctx.addItem(addInfo(ctx.sessionId, "已取消 RNS 恢复，保持当前状态。", "c"));
      return;
    }

    checkingRestore = true;
    ctx.clearInterruptRequested();
    const result = await requestRns<RnsPendingOperation>(ctx, "rns.restore", {
      request_id: randomUUID(),
      k: selected.k,
      snapshot: payload.snapshot,
      event_id: selected.event_id,
    });
    if (result.state !== "pending" || typeof result.operation_id !== "string" || !result.operation_id.trim()) {
      throw new Error("服务端未返回有效的 RNS 恢复请求标识。");
    }
    ctx.addItem(addInfo(ctx.sessionId, "已提交 RNS 恢复，正在等待结果。", "r"));
    await waitForRestore(ctx, result.operation_id, selected.k);
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    if (!checkingRestore && ctx.isInterruptRequested() && message === "interrupted by Ctrl+C") {
      ctx.clearInterruptRequested();
      ctx.addItem(addInfo(ctx.sessionId, "已取消 RNS 恢复，保持当前状态。", "c"));
      return;
    }
    if (checkingRestore && ctx.isInterruptRequested()) ctx.clearInterruptRequested();
    const summary = checkingRestore ? "RNS 恢复结果未确认，请重新使用 /rns 查看。" : "RNS 操作失败。";
    ctx.addItem(addError(ctx.sessionId, `${summary}\n${message}`));
  }
}

export function createRnsCommand(): SlashCommand {
  return {
    name: "rns",
    description: "列出 RNS 回滚点或恢复文件（不经过 LLM）",
    usage: "/rns",
    example: "/rns",
    kind: CommandKind.BUILT_IN,
    takesArgs: false,
    action: executeRns,
  };
}
