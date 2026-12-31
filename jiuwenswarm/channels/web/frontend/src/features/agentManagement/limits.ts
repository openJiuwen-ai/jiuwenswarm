import type { AgentDraft, AgentGroupDraft } from './types';

export const AGENT_NAME_MAX_LENGTH = 50;
export const AGENT_DESCRIPTION_MAX_LENGTH = 2000;
export const AGENT_CUSTOM_TAG_MAX_LENGTH = 20;

export const EXPERT_LIMITS = {
  name: AGENT_NAME_MAX_LENGTH,
  description: AGENT_DESCRIPTION_MAX_LENGTH,
  persona: 32 * 1024,
  instruction: 32 * 1024,
  skills: 50,
  mcps: 20,
  members: 20,
} as const;

type LimitField = keyof typeof EXPERT_LIMITS;

export function exceededExpertLimit(draft: AgentDraft | AgentGroupDraft): LimitField | null {
  if (draft.name.trim().length > EXPERT_LIMITS.name) return 'name';
  if (draft.description.trim().length > EXPERT_LIMITS.description) return 'description';
  const field = 'memberIds' in draft ? 'instruction' : 'persona';
  if (new TextEncoder().encode(draft.persona.trim()).length > EXPERT_LIMITS[field]) return field;
  if (draft.skillRefs.length > EXPERT_LIMITS.skills) return 'skills';
  if ('memberIds' in draft) {
    if (draft.memberIds.length + 1 > EXPERT_LIMITS.members) return 'members';
  } else if (!draft.useExternalHarness && new Set(draft.mcpRefs).size > EXPERT_LIMITS.mcps) {
    return 'mcps';
  }
  return null;
}

// Direct package RPCs and assets.import use different error envelopes.
export function expertLimitFromError(error: unknown): LimitField | null {
  const payload = (error as { payload?: { detail_key?: string; details?: { detail_key?: string } } })?.payload;
  const key = payload?.detail_key ?? payload?.details?.detail_key;
  return (Object.keys(EXPERT_LIMITS) as LimitField[]).find((field) => key === `agentManagement.limits.${field}`) ?? null;
}
