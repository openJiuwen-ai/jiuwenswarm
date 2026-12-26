/**
 * Generic lifecycle hooks and dynamic runtime registry for application plugin task outlets.
 *
 * Allows application plugins (both bundled and dynamically loaded) to persist
 * session-scoped state right before a turn is sent (`beforeTurn`) or before a
 * chat send flushes (`beforeChatSend`), without coupling the host UI to any
 * domain-specific plugin code.
 */

export interface ApplicationPluginBeforeTurnContext {
  sessionId: string;
  newSession?: boolean;
  agentTemplateName?: string | null;
  enableSessionMcp?: (mcpName: string) => void;
}

export interface ApplicationPluginTaskHooks {
  pluginId: string;
  beforeChatSend?: (sessionId: string) => Promise<void> | void;
  beforeTurn?: (ctx: ApplicationPluginBeforeTurnContext) => Promise<void> | void;
}

const dynamicHooks = new Map<string, ApplicationPluginTaskHooks>();

/**
 * Register (or replace) lifecycle hooks for one application plugin.
 * Returns an idempotent disposer that unregisters this exact hook registration.
 */
export function registerApplicationPluginTaskHooks(hooks: ApplicationPluginTaskHooks): () => void {
  const id = String(hooks.pluginId || '').trim();
  if (!id) {
    throw new Error('application plugin hooks require a non-empty pluginId');
  }
  dynamicHooks.set(id, hooks);
  return () => {
    if (dynamicHooks.get(id) === hooks) {
      dynamicHooks.delete(id);
    }
  };
}

export function clearApplicationPluginTaskHooks(): void {
  dynamicHooks.clear();
}

export function listRegisteredApplicationPluginTaskHooks(): ApplicationPluginTaskHooks[] {
  return Array.from(dynamicHooks.values());
}

/**
 * Run all bundled and dynamically registered `beforeChatSend` hooks.
 * Errors propagate fail-closed to prevent dispatching an inconsistent message.
 */
export async function runApplicationPluginBeforeChatSend(
  sessionId: string,
  bundled: ReadonlyArray<((sessionId: string) => Promise<void> | void) | undefined> = [],
): Promise<void> {
  const tasks: Array<Promise<void> | void> = [];
  for (const fn of bundled) {
    if (fn) tasks.push(fn(sessionId));
  }
  for (const entry of dynamicHooks.values()) {
    if (entry.beforeChatSend) tasks.push(entry.beforeChatSend(sessionId));
  }
  await Promise.all(tasks);
}

/**
 * Run all bundled and dynamically registered `beforeTurn` hooks before sending a turn.
 * Errors propagate fail-closed so the host aborts dispatch and preserves the user's draft.
 */
export async function runApplicationPluginBeforeTurn(
  ctx: ApplicationPluginBeforeTurnContext,
  bundled: ReadonlyArray<((ctx: ApplicationPluginBeforeTurnContext) => Promise<void> | void) | undefined> = [],
): Promise<void> {
  if (!ctx.sessionId) return;
  const tasks: Array<Promise<void> | void> = [];
  for (const fn of bundled) {
    if (fn) tasks.push(fn(ctx));
  }
  for (const entry of dynamicHooks.values()) {
    if (entry.beforeTurn) tasks.push(entry.beforeTurn(ctx));
  }
  await Promise.all(tasks);
}
