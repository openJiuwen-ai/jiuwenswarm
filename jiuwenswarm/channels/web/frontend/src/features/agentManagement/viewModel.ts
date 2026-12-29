import { matchesAssetName } from '../assetNameSearch';
import { resolveAgentGroupSelectionId } from './port';
import { AGENT_TAG_OPTIONS } from './tagOptions';
import type {
  AgentCatalogItem,
  AgentDetail,
  AgentGroupCatalogItem,
  AgentGroupDetail,
  AgentGroupDraft,
  AgentGroupMember,
  DefinitionFileEntry,
} from './types';

export type CatalogScope = 'catalog' | 'mine';

export type CatalogViewModel = {
  items: AgentCatalogItem[];
  totalItems: number;
};

export type GroupCatalogScope = 'catalog' | 'mine';

export type GroupCatalogViewModel = {
  items: AgentGroupCatalogItem[];
  totalItems: number;
};

/**
 * Category tabs are derived from the loaded marketplace data: every distinct
 * non-empty category becomes a tab, ordered by frequency. No artificial
 * "Other" bucket is synthesized, so tabs stay consistent with the catalog.
 */
export function collectCategories(categories: readonly string[]): string[] {
  const counts = new Map<string, number>();
  for (const raw of categories) {
    const category = raw.trim();
    if (!category) continue;
    counts.set(category, (counts.get(category) ?? 0) + 1);
  }
  return [...counts.entries()]
    .sort((a, b) => b[1] - a[1])
    .map(([key]) => key);
}

function matchesCategory(category: string, itemCategory: string): boolean {
  if (!category) return true;
  return itemCategory.trim() === category;
}

export function findFirstPreviewableFile(entries: DefinitionFileEntry[]): string | null {
  const preferred = entries.find(
    (entry) =>
      entry.visible !== false &&
      entry.kind === 'file' &&
      entry.relativePath.toLowerCase().startsWith('persona/') &&
      entry.previewable,
  );
  if (preferred) return preferred.relativePath;

  for (const entry of entries) {
    if (entry.visible === false) continue;
    if (entry.kind === 'file' && entry.previewable) return entry.relativePath;
    const nested = entry.children ? findFirstPreviewableFile(entry.children) : null;
    if (nested) return nested;
  }
  return null;
}

export function mergeAgentDetailWithCatalog(
  detail: AgentDetail,
  catalogItem: AgentCatalogItem | undefined,
): AgentDetail {
  if (!catalogItem) return detail;
  return {
    ...detail,
    id: catalogItem.id,
    runtimePackageName: catalogItem.runtimePackageName,
    ...(catalogItem.hubAssetId ? { hubAssetId: catalogItem.hubAssetId } : {}),
    displayName: catalogItem.displayName,
    category: catalogItem.category,
    source: catalogItem.source,
    installed: catalogItem.installed,
    connectionState: catalogItem.connectionState,
    ...(catalogItem.enabled !== undefined ? { enabled: catalogItem.enabled } : {}),
    ...(catalogItem.updateAvailable !== undefined ? { updateAvailable: catalogItem.updateAvailable } : {}),
    tags: detail.tags.length > 0 ? detail.tags : catalogItem.tags,
    avatarUrl: detail.avatarUrl || catalogItem.avatarUrl,
    ...(catalogItem.version ? { version: catalogItem.version } : {}),
  };
}

export function mergeAgentGroupDetailWithCatalog(
  detail: AgentGroupDetail,
  catalogItem: AgentGroupCatalogItem | undefined,
): AgentGroupDetail {
  if (!catalogItem) return detail;
  return {
    ...detail,
    id: catalogItem.id,
    name: catalogItem.name,
    displayName: catalogItem.displayName,
    category: catalogItem.category,
    source: catalogItem.source,
    installed: catalogItem.installed,
    memberCount: catalogItem.memberCount,
    members: detail.members.length > 0 ? detail.members : catalogItem.members,
    skills: detail.skills.length > 0 ? detail.skills : catalogItem.skills,
    tags: detail.tags.length > 0 ? detail.tags : catalogItem.tags,
    avatarUrl: detail.avatarUrl || catalogItem.avatarUrl,
    capabilities: catalogItem.capabilities,
  };
}

/** 详情页数据回填编辑草稿。detail.leaderId 是写死的 "leader" 占位，负责人从 members.role 取；
 * 技能取 groupSkills（团级清单），skills 是含成员私有技能的展示合集，回填会在保存时被后端校验拒绝。 */
export function groupDetailToDraft(detail: AgentGroupDetail): AgentGroupDraft {
  const presetIds = new Set<string>(AGENT_TAG_OPTIONS.map((option) => option.id));
  const tagIds = detail.tags.map((tag) => tag.id).filter((id) => presetIds.has(id));
  const customTags = detail.tags.filter((tag) => !presetIds.has(tag.id)).map((tag) => tag.label);
  const leader = detail.members.find((member) => member.role === 'leader');
  return {
    id: detail.id,
    name: detail.displayName,
    description: detail.description,
    persona: detail.persona,
    personaLanguage: detail.personaLanguage,
    category: detail.category,
    tagIds,
    customTags,
    leaderId: leader?.agentTemplateId ?? '',
    memberIds: detail.members
      .filter((member) => member.role !== 'leader')
      .map((member) => member.agentTemplateId),
    skillRefs: detail.groupSkills.map((skill) => skill.id),
    suggestedPrompts: detail.quickInputs,
  };
}

export type UnresolvedGroupSelection = { id: string; displayName: string };

/** 草稿里源专家已不在可用列表的 id（如已被删除）。展示名优先取团内成员快照，
 * 快照也没有时退回原始 id，保证编辑器能把"看不见的坏 id"显示出来供用户移除。 */
export function findUnresolvedGroupSelections(
  ids: readonly string[],
  agents: readonly Pick<AgentCatalogItem, 'id' | 'runtimePackageName'>[],
  snapshots: readonly Pick<AgentGroupMember, 'id' | 'agentTemplateId' | 'displayName'>[] = [],
): UnresolvedGroupSelection[] {
  const resolvable = new Set<string>();
  for (const agent of agents) {
    const selectionId = resolveAgentGroupSelectionId(agent);
    if (selectionId) resolvable.add(selectionId);
    if (agent.id.trim()) resolvable.add(agent.id.trim());
  }
  return ids
    .filter((id) => id.trim() && !resolvable.has(id))
    .map((id) => {
      const snapshot = snapshots.find((member) => member.agentTemplateId === id || member.id === id);
      return { id, displayName: snapshot?.displayName || id };
    });
}

export type MemberSyncTarget = {
  /** 后端 needsMemberSync 原始项："leader" 或成员源专家 id */
  key: string;
  displayName: string;
  isLeader: boolean;
};

/** 把 needsMemberSync 成员名映射为可展示条目：源专家目录名优先，其次团内快照名，最后原样兜底。 */
export function describeMemberSyncTargets(
  changed: readonly string[],
  detail: Pick<AgentGroupDetail, 'members'>,
  agents: readonly Pick<AgentCatalogItem, 'id' | 'runtimePackageName' | 'displayName'>[],
): MemberSyncTarget[] {
  return changed.map((key) => {
    const isLeader = key === 'leader';
    const agent = agents.find((item) => item.id === key || item.runtimePackageName === key);
    const member = detail.members.find((item) => item.agentTemplateId === key || item.id === key);
    const fallback = isLeader
      ? detail.members.find((item) => item.role === 'leader')?.displayName
      : member?.displayName;
    return { key, displayName: agent?.displayName || fallback || key, isLeader };
  });
}

export function buildCatalogViewModel(
  catalog: AgentCatalogItem[],
  options: {
    scope: CatalogScope;
    category: string;
    query: string;
  },
): CatalogViewModel {
  const query = options.query.trim().toLocaleLowerCase();
  const items = catalog.filter((item) => {
    if (options.scope === 'catalog' && item.source !== 'builtin' && item.source !== 'hub') {
      return false;
    }
    if (options.scope === 'mine' && item.source !== 'local' && !item.installed) {
      return false;
    }
    if (options.scope === 'catalog' && !matchesCategory(options.category, item.category)) {
      return false;
    }
    if (!query) {
      return true;
    }
    if (options.scope === 'mine') return matchesAssetName(query, [item.displayName]);
    return `${item.displayName} ${item.description} ${item.category}`.toLocaleLowerCase().includes(query);
  });
  return {
    items,
    totalItems: items.length,
  };
}

export function buildGroupCatalogViewModel(
  catalog: AgentGroupCatalogItem[],
  options: {
    scope: GroupCatalogScope;
    category: string;
    query: string;
    installation?: 'all' | 'installed' | 'uninstalled';
  },
): GroupCatalogViewModel {
  const query = options.query.trim().toLocaleLowerCase();
  const filtered = catalog.filter(item => {
    if (options.scope === 'catalog' && item.source !== 'builtin' && item.source !== 'hub') return false;
    if (options.scope === 'mine' && item.source !== 'local' && !item.installed) return false;
    if (
      options.installation &&
      options.installation !== 'all' &&
      item.installed !== (options.installation === 'installed')
    )
      return false;
    if (options.scope === 'catalog' && !matchesCategory(options.category, item.category)) return false;
    if (!query) return true;
    if (options.scope === 'mine') return matchesAssetName(query, [item.displayName]);
    const tags = item.tags.map(tag => tag.label).join(' ');
    return `${item.name} ${item.displayName} ${item.description} ${item.category} ${tags}`
      .toLocaleLowerCase()
      .includes(query);
  });
  return {
    items: filtered,
    totalItems: filtered.length,
  };
}
