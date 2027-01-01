import type { CatalogCacheMetadata, CatalogItems } from '../catalogCache';
import type {
  AgentCatalogItem,
  AgentDetail,
  AgentDraft,
  AgentFileContent,
  AgentManagementErrorShape,
  AgentManagementSource,
  AgentSelectionIntent,
  AgentGroupCatalogItem,
  AgentGroupDetail,
  AgentGroupDraft,
  AgentGroupSelectionIntent,
  DefinitionFileEntry,
  McpOption,
  SkillOption,
} from './types';
import { resolveAgentGroupTagPayload } from './tagOptions';
import { generateUuidV4 } from '../../utils/uuid';

export type AgentInstallResult =
  | { kind: 'ok' }
  | {
      kind: 'auth_required';
      id: string;
      authId: string;
      mcpId: string;
      prompt: string;
      fields: Array<{ name: string; type: string; label: string }>;
    };

export class AgentManagementError extends Error implements AgentManagementErrorShape {
  code: string;
  retriable: boolean;
  payload?: unknown;

  constructor(message: string, code = 'agent_management_request_failed', retriable = true, payload?: unknown) {
    super(message);
    this.name = 'AgentManagementError';
    this.code = code;
    this.retriable = retriable;
    this.payload = payload;
  }
}

export class AgentInstallPendingError extends AgentManagementError {
  pendingConnectors: string[];

  constructor(message: string, pendingConnectors: string[]) {
    super(message, 'agent_install_pending', true);
    this.name = 'AgentInstallPendingError';
    this.pendingConnectors = pendingConnectors;
  }
}

export interface AgentCatalogListOptions {
  enrichTags?: boolean;
  filter?: 'builtin+hub' | 'mine';
  includeTeamCompatibility?: boolean;
  query?: string;
  /** 企业版列表遇到 Pod 冷启动时回调。个人版不会触发。 */
  onPodStarting?: () => void;
}

export interface SkillListOptions {
  includeTeamMarketplace?: boolean;
  onTeamMarketplaceLoaded?: (options: SkillOption[], cache?: CatalogCacheMetadata) => void;
}

export interface AgentManagementClient {
  readonly source: AgentManagementSource;
  listCatalog(options?: AgentCatalogListOptions): Promise<CatalogItems<AgentCatalogItem>>;
  getDefinition(id: string): Promise<AgentDetail>;
  getDefinitionFiles(id: string): Promise<DefinitionFileEntry[]>;
  getDefinitionFile(id: string, relativePath: string): Promise<AgentFileContent>;
  listSkillOptions(options?: SkillListOptions): Promise<SkillOption[]>;
  listMcpOptions(): Promise<McpOption[]>;
  installSkill(option: SkillOption): Promise<void>;
  createAgent(draft: AgentDraft): Promise<void>;
  updateAgent(draft: AgentDraft): Promise<void>;
  deleteDefinition(id: string): Promise<void>;
  importAgentTemplate(path: string): Promise<{ id: string }>;
  installDefinition(id: string): Promise<AgentInstallResult>;
  uninstallDefinition(id: string): Promise<{ notice?: string }>;
}

export interface AgentGroupListOptions {
  filter?: 'builtin' | 'builtin+hub' | 'local' | 'all';
  cache_mode?: 'prefer_cache';
  query?: string;
  purpose?: 'organization';
  session_id?: string;
}

export interface AgentGroupUpdateOptions {
  /** 成员同步确认：true 时后端把漂移成员强制同步为源专家当前版本。 */
  forceMemberSync?: boolean;
  language?: 'zh' | 'en';
}

/** update 双出参：成功返回新包 id；检出成员漂移时返回待同步成员名列表（不落盘）。 */
export type AgentGroupUpdateOutcome = { id: string } | { needsMemberSync: string[] };

export interface AgentGroupManagementClient {
  readonly source: AgentManagementSource;
  listGroups(options?: AgentGroupListOptions): Promise<CatalogItems<AgentGroupCatalogItem>>;
  getGroup(id: string): Promise<AgentGroupDetail>;
  getGroupFiles(id: string): Promise<DefinitionFileEntry[]>;
  getGroupFile(id: string, relativePath: string): Promise<AgentFileContent>;
  createGroup(draft: AgentGroupDraft): Promise<{ id: string }>;
  updateGroup(draft: AgentGroupDraft, options?: AgentGroupUpdateOptions): Promise<AgentGroupUpdateOutcome>;
  importGroup(path: string): Promise<{ id: string }>;
  installGroup(id: string): Promise<void>;
  uninstallGroup(id: string): Promise<{ notice?: string }>;
}

function derivePackageId(name: string, fallbackPrefix: 'agent' | 'agent-group'): string {
  const slug = name.trim().toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
  // Preserve the 50-character ID budget, including the UUID suffix.
  const prefix = slug.length >= 3 ? slug.slice(0, 13) : fallbackPrefix;
  return `${prefix}-${generateUuidV4()}`;
}

export function deriveAgentId(name: string): string {
  return derivePackageId(name, 'agent');
}

export function deriveAgentGroupId(name: string): string {
  return derivePackageId(name, 'agent-group');
}

export function buildAgentGroupCreatePayload(draft: AgentGroupDraft): Record<string, unknown> {
  const id = draft.id.trim();
  const memberIds = Array.from(new Set(draft.memberIds.map(memberId => memberId.trim()).filter(Boolean)))
    .filter(memberId => memberId !== draft.leaderId.trim());
  const payload: Record<string, unknown> = {
    id,
    name: draft.name.trim(),
    description: draft.description.trim(),
    persona: draft.persona.trim(),
    leaderId: draft.leaderId.trim(),
    memberIds,
    skills: Array.from(new Set(draft.skillRefs.map(skill => skill.trim()).filter(Boolean))),
    quickInputs: draft.suggestedPrompts.map(prompt => prompt.trim()).filter(Boolean),
  };
  if (draft.category.trim()) payload.category = draft.category.trim();
  const tags = resolveAgentGroupTagPayload(draft.tagIds, draft.customTags);
  if (tags.length > 0) payload.tags = tags;
  return payload;
}

export function buildAgentGroupUpdatePayload(
  draft: AgentGroupDraft,
  options: AgentGroupUpdateOptions = {},
): Record<string, unknown> {
  const payload = buildAgentGroupCreatePayload(draft);
  payload.language = options.language ?? 'zh';
  if (options.forceMemberSync) payload.forceMemberSync = true;
  return payload;
}

export function resolveAgentGroupSelectionId(
  agent: Pick<AgentCatalogItem, 'id' | 'runtimePackageName'>,
): string {
  return agent.runtimePackageName.trim() || agent.id.trim();
}

/** Team selection is keyed by runtime package, even when catalog entries have different source IDs. */
export function dedupeAgentGroupOptions(agents: AgentCatalogItem[]): AgentCatalogItem[] {
  const bySelectionId = new Map<string, AgentCatalogItem>();
  for (const agent of agents) {
    const selectionId = resolveAgentGroupSelectionId(agent);
    const previous = bySelectionId.get(selectionId);
    if (!previous || (!previous.installed && agent.installed)) {
      bySelectionId.set(selectionId, agent);
    }
  }
  return Array.from(bySelectionId.values());
}

export function isAgentGroupAgentSelectable(
  agent: Pick<AgentCatalogItem, 'source' | 'installed' | 'teamCompatible'>,
  mode: 'leader' | 'member',
): boolean {
  if (!agent.installed) return false;
  if (agent.source === 'hub' && !agent.teamCompatible) return false;
  return mode === 'leader'
    ? agent.teamCompatible?.leader !== false
    : agent.teamCompatible?.member !== false;
}

/** A selected/pending/bound Expert Team owns the Team skill slot for the session. */
export function isAgentGroupSelected(
  mode: string | undefined,
  intent: AgentGroupSelectionIntent | undefined,
  boundGroupId?: string | null,
  pendingGroupId?: string | null,
): boolean {
  if (mode !== 'team') return false;
  if (boundGroupId?.trim() || pendingGroupId?.trim()) return true;
  return intent?.kind === 'select' && Boolean(intent.id.trim());
}

export function resolveSelectedSkillsForRequest(
  mode: string | undefined,
  selectedSkills: string[],
  intent: AgentGroupSelectionIntent | undefined,
  boundGroupId?: string | null,
  pendingGroupId?: string | null,
): string[] {
  return isAgentGroupSelected(mode, intent, boundGroupId, pendingGroupId) ? [] : selectedSkills;
}

/** Enterprise uses standalone creator skills; personal edition uses the builtin catalog. */
export function resolveChatCreateSkill(kind: 'agent' | 'group', enterprise: boolean): string {
  if (!enterprise) return 'workswarm-builtin';
  return kind === 'group' ? 'agent-group-creator' : 'agent-creator';
}

export function buildAgentGroupSelectionPayloadForMode(
  mode: string | undefined,
  intent: AgentGroupSelectionIntent,
  boundGroupId?: string | null,
  allowUnboundSelection = true,
): Record<string, string> {
  if (
    mode !== 'team'
    || boundGroupId?.trim()
    || !allowUnboundSelection
    || intent.kind !== 'select'
    || !intent.id.trim()
  ) return {};
  return { agent_group_name: intent.id.trim() };
}

export function isExternalHarnessCatalogItem(
  item: Pick<AgentCatalogItem, 'runtime'>,
): boolean {
  return Boolean(item.runtime?.provider_name?.trim());
}

export function buildDefinitionSelectionPayload(intent: AgentSelectionIntent): Record<string, string> {
  if (intent.kind === 'select') {
    return { agent_template_name: intent.id };
  }
  if (intent.kind === 'clear') {
    return { agent_template_name: '' };
  }
  return {};
}

export function buildDefinitionSelectionPayloadForMode(
  mode: string | undefined,
  intent: AgentSelectionIntent,
): Record<string, string> {
  return mode === 'agent' ? buildDefinitionSelectionPayload(intent) : {};
}
