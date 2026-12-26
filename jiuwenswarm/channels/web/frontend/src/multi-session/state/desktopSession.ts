import { isLocalDesktop } from '../../edition';
import type { SessionRuntime } from '../../stores/sessionStore';

// Mark the destination before session.create allocates the conversation.
export function desktopSessionTarget(runtime?: SessionRuntime | null): Record<string, string> {
  if (!isLocalDesktop()) return {};
  if (runtime?.mode === 'agent' && runtime.agentSelectionIntent?.kind === 'select') {
    const choice = runtime.agentSelectionIntent as { id: string; runtimeTemplateId?: string };
    return { desktop_engine: choice.runtimeTemplateId || choice.id };
  }
  if (runtime?.mode === 'team' && runtime.agentGroupSelectionIntent?.kind === 'select') {
    return { desktop_expert_group: runtime.agentGroupSelectionIntent.id };
  }
  return {};
}
