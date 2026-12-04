import type { ChatSendOptions } from '../types';

const remembered = new Set<string>();
const key = (sessionId: string) => `group-chat-input:${sessionId}`;

/** Remember conversations reported by the server as group chat. */
export function rememberGroupChatInput(sessionId: string): void {
  remembered.add(sessionId);
  try {
    window.sessionStorage.setItem(key(sessionId), '1');
  } catch {
    /* Storage may be unavailable. */
  }
}

export function isRememberedGroupChat(sessionId: string): boolean {
  let enabled = remembered.has(sessionId);
  try {
    enabled ||= window.sessionStorage.getItem(key(sessionId)) === '1';
  } catch {
    /* Use this page's state. */
  }
  return enabled;
}

export function defaultGroupChatInput(sessionId: string): ChatSendOptions['groupChat'] {
  return isRememberedGroupChat(sessionId)
    ? { sessionId, clientMessageId: crypto.randomUUID(), mentions: [] }
    : undefined;
}
