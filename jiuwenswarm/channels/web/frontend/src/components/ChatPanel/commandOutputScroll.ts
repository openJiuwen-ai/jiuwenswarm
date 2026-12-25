import type { Message } from '../../types/message';

/**
 * 斜杠命令结果作为本地消息直接写入会话，不经过普通发送的强制滚底流程；
 * 这里只在“尾部新追加了一条命令结果消息”时要求滚底，原地替换（如 pending -> 结果）
 * 与普通消息一样由跟随底部逻辑处理，避免用户等待时主动上翻被再次拉回。
 */
export function resolveTailCommandOutputScroll(
  previousTailCommandId: string | null,
  messages: Message[],
): { forceScroll: boolean; nextTailCommandId: string | null } {
  const last = messages[messages.length - 1];
  const nextTailCommandId = last?.isCommandOutput ? last.id : null;
  return {
    forceScroll: nextTailCommandId !== null && nextTailCommandId !== previousTailCommandId,
    nextTailCommandId,
  };
}
