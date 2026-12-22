/**
 * 我的技能批量卸载的纯判断：可卸载范围、请求项和失败项回选。
 */
import type { InstalledPluginItem, SkillItem } from './types';
import { isAdminManagedSkill } from './skillPanelUtils';

export const BATCH_UNINSTALL_LIMIT = 50;
export const BATCH_UNINSTALL_TIMEOUT_MS = 120_000;

export type BatchUninstallRequestItem = {
  name: string;
  origin?: string;
};

export type BatchUninstallResultItem = {
  name: string;
  origin?: string;
  success: boolean;
  error_code?: string;
  error_message?: string;
  detail_key?: string;
  removed_with_pack?: boolean;
};

type InstalledName = Pick<InstalledPluginItem, 'plugin_name'>;

export function isBatchUninstallableSkill(
  skill: Pick<SkillItem, 'source_type' | 'source'>,
  enterpriseEdition = false,
): boolean {
  return !isAdminManagedSkill(skill, enterpriseEdition);
}

export function skillBatchListKey(skill: Pick<SkillItem, 'path' | 'source' | 'name'>): string {
  return skill.path || `${skill.source || 'local'}:${skill.name}`;
}

export function visibleBatchUninstallableSkills<T extends Pick<SkillItem, 'source_type' | 'source'>>(
  skills: T[],
  enterpriseEdition = false,
): T[] {
  return skills.filter((skill) => isBatchUninstallableSkill(skill, enterpriseEdition));
}

export function canSubmitBatchUninstall(count: number): boolean {
  return count >= 1 && count <= BATCH_UNINSTALL_LIMIT;
}

function requestIdentity(name: string, origin: string | undefined): string {
  return `${name}\n${String(origin || '').trim()}`;
}

export function uninstallRequestName(
  skill: Pick<SkillItem, 'name'>,
  installedSkillMap: Map<string, InstalledName>,
): string {
  return installedSkillMap.get(skill.name)?.plugin_name || skill.name;
}

export function buildBatchUninstallItems(
  selected: Array<Pick<SkillItem, 'name' | 'origin'>>,
  installedSkillMap: Map<string, InstalledName>,
): BatchUninstallRequestItem[] {
  const seen = new Set<string>();
  const items: BatchUninstallRequestItem[] = [];
  for (const skill of selected) {
    const name = uninstallRequestName(skill, installedSkillMap);
    const origin = String(skill.origin || '').trim();
    const identity = requestIdentity(name, origin);
    if (seen.has(identity)) continue;
    seen.add(identity);
    items.push(origin ? { name, origin } : { name });
  }
  return items;
}

export function retainFailedBatchSkills<T extends Pick<SkillItem, 'name' | 'origin'>>(
  selected: T[],
  results: BatchUninstallResultItem[],
  installedSkillMap: Map<string, InstalledName>,
): T[] {
  const failed = new Set(
    results.filter((item) => !item.success).map((item) => requestIdentity(item.name, item.origin)),
  );
  return selected.filter((skill) => {
    const name = uninstallRequestName(skill, installedSkillMap);
    return failed.has(requestIdentity(name, skill.origin));
  });
}

export function batchUninstallErrorKey(errorCode: string | undefined): string {
  switch (errorCode) {
    case 'prebuilt_not_removable':
      return 'skills.batchUninstall.errors.prebuiltNotRemovable';
    case 'SKILL_REFERENCED_BY_PACK':
      return 'skills.batchUninstall.errors.referenced';
    case 'SKILL_REMOVE_FAILED':
      return 'skills.batchUninstall.errors.removeFailed';
    case 'SKILL_INVENTORY_BUSY':
      return 'skills.inventoryBusy';
    case 'not_found':
      return 'skills.batchUninstall.errors.notFound';
    case 'invalid_params':
      return 'skills.batchUninstall.errors.invalid';
    case 'batch_too_large':
      return 'skills.batchUninstall.errors.tooMany';
    default:
      return 'skills.batchUninstall.errors.failed';
  }
}
