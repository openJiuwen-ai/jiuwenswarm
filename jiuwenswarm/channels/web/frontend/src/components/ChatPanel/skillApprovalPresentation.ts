export type SkillSourceDisplayNames = ReadonlyMap<string, string>;
export type SkillTrustBadge = 'builtin' | 'prebuilt' | null;

type SkillSourceProviderSummary = {
  source_id?: unknown;
  display_name?: unknown;
};

export function buildSkillSourceDisplayNameMap(
  providers: readonly SkillSourceProviderSummary[] | undefined,
): SkillSourceDisplayNames {
  const displayNames = new Map<string, string>();
  for (const provider of providers ?? []) {
    const sourceId = typeof provider.source_id === 'string' ? provider.source_id.trim() : '';
    const displayName = typeof provider.display_name === 'string' ? provider.display_name.trim() : '';
    if (sourceId && displayName) displayNames.set(sourceId, displayName);
  }
  return displayNames;
}

export function resolveSkillSourceDisplayName(
  sourceId: string,
  displayNames: SkillSourceDisplayNames,
): string {
  return displayNames.get(sourceId) || sourceId;
}

export function normalizeSkillSourceType(sourceType: unknown): string | undefined {
  return typeof sourceType === 'string' ? sourceType.trim().toLowerCase() || undefined : undefined;
}

export function resolveSkillTrustBadge(
  trust: string | undefined,
  sourceType: unknown,
): SkillTrustBadge {
  if (trust !== 'builtin') return null;
  const normalized = normalizeSkillSourceType(sourceType);
  return normalized === 'prebuilt' || normalized === 'builtin' ? normalized : null;
}
