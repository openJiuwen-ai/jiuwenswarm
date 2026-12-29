/**
 * 将 SkillNet / GitHub 技能目录 URL 规范化为可比较形式（主机小写、去尾斜杠等）。
 * 用于搜索结果 skill_url 与本地 skills[].origin 对照。
 */
export function normalizeSkillNetUrl(raw: string): string {
  const s = raw.trim();
  if (!s) return "";
  try {
    const u = new URL(s.startsWith("http://") || s.startsWith("https://") ? s : `https://${s}`);
    if (u.hostname.toLowerCase() === "github.com") {
      u.protocol = "https:";
    }
    u.hostname = u.hostname.toLowerCase();
    let path = u.pathname;
    if (path.length > 1 && path.endsWith("/")) {
      path = path.slice(0, -1);
    }
    return `${u.origin}${path}${u.search}${u.hash}`;
  } catch {
    return s.replace(/\/$/, "").toLowerCase();
  }
}

/** ClawHub 本地 skills[].origin：有发布者时用 clawhub:owner/slug，避免同名 slug 误判已安装。 */
export function buildClawHubOrigin(slug: string, ownerHandle?: string | null): string {
  const s = String(slug || "").trim();
  const owner = String(ownerHandle || "").trim();
  if (!s) return "";
  return owner ? `clawhub:${owner}/${s}` : `clawhub:${s}`;
}

/** 判断 ClawHub 搜索结果是否已安装：优先 owner+slug，并兼容旧版 clawhub:slug / 缺 owner 时的 owner/slug。 */
export function isClawHubOriginInstalled(
  slug: string,
  ownerHandle: string | null | undefined,
  installedOrigins: ReadonlySet<string> | undefined
): boolean {
  if (!installedOrigins?.size) return false;
  const s = String(slug || "").trim();
  if (!s) return false;
  const owner = String(ownerHandle || "").trim();
  const legacyOrigin = normalizeSkillNetUrl(buildClawHubOrigin(s));
  if (owner) {
    if (installedOrigins.has(normalizeSkillNetUrl(buildClawHubOrigin(s, owner)))) return true;
    // 升级前记录可能仍是 clawhub:slug（磁盘按 slug 唯一）
    return installedOrigins.has(legacyOrigin);
  }
  if (installedOrigins.has(legacyOrigin)) return true;
  // 搜索项缺 owner 时，兼容新安装写入的 clawhub:owner/slug
  const slugCf = s.toLowerCase();
  for (const origin of installedOrigins) {
    const n = normalizeSkillNetUrl(origin);
    if (n.startsWith("clawhub:") && n.endsWith(`/${slugCf}`)) return true;
  }
  return false;
}

/** 广场 / 在线搜索条目：用 origin 反查本地技能名（SKILL.md name 可能 ≠ slug）。 */
export type MarketplaceInstallRef = {
  source?: string | null;
  name: string;
  identifier?: string | null;
  asset_id?: string;
  owner_handle?: string | null;
};

export type LocalSkillOriginRef = {
  name: string;
  origin?: string | null;
  /** 已安装 workswarm-builtin 的子能力目录名 */
  catalog_capabilities?: readonly string[];
};

export const BUILTIN_CATALOG_NAME = "workswarm-builtin";

function installedCatalogCapabilities(localSkills: readonly LocalSkillOriginRef[]): ReadonlySet<string> {
  for (const local of localSkills) {
    if (local.name === BUILTIN_CATALOG_NAME) {
      return new Set(local.catalog_capabilities ?? []);
    }
  }
  return new Set();
}

/** 广场商品名已是安装中的内置子能力时，返回应打开的本地技能名。 */
function catalogInstallName(
  skill: MarketplaceInstallRef,
  localSkills: readonly LocalSkillOriginRef[],
  installedNames?: ReadonlySet<string>,
): string | null {
  if (!installedCatalogCapabilities(localSkills).has(skill.name)) return null;
  const catalogPresent =
    localSkills.some((item) => item.name === BUILTIN_CATALOG_NAME) ||
    Boolean(installedNames?.has(BUILTIN_CATALOG_NAME));
  if (!catalogPresent) return null;
  if (installedNames?.has(skill.name)) return skill.name;
  return BUILTIN_CATALOG_NAME;
}

export function builtinCapabilityForMarketplaceSkill(
  skill: { name: string },
  localName: string | null,
): string | undefined {
  if (localName === BUILTIN_CATALOG_NAME && skill.name && skill.name !== localName) {
    return skill.name;
  }
  return undefined;
}

/**
 * 解析广场技能对应的本地已安装技能名。
 * ClawHub / SkillNet 按 origin 匹配，未命中再回退到 name。
 * TeamSkillsHub 带有 asset_id 或 identifier 时只认 teamskillshub:<id>，
 * 同名的另一条商品不能显示为已安装。
 * 已安装 workswarm-builtin 的子能力按总目录打开。
 */
export function resolveMarketplaceInstalledLocalName(
  skill: MarketplaceInstallRef,
  localSkills: readonly LocalSkillOriginRef[],
  installedNames?: ReadonlySet<string>,
): string | null {
  const source = String(skill.source || "teamskillshub").trim().toLowerCase();
  const identifier = String(skill.identifier || skill.asset_id || skill.name || "").trim();

  if (source === "clawhub") {
    const slug = identifier || skill.name;
    const owner = String(skill.owner_handle || "").trim();
    const slugCf = slug.toLowerCase();
    for (const local of localSkills) {
      const origin = local.origin?.trim();
      if (!origin) continue;
      const n = normalizeSkillNetUrl(origin);
      if (!n.startsWith("clawhub:")) continue;
      if (owner) {
        if (n === normalizeSkillNetUrl(buildClawHubOrigin(slug, owner))) return local.name;
        // 兼容旧版 clawhub:slug
        if (n === normalizeSkillNetUrl(buildClawHubOrigin(slug))) return local.name;
      } else if (n === normalizeSkillNetUrl(buildClawHubOrigin(slug))) {
        return local.name;
      } else if (n.endsWith(`/${slugCf}`)) {
        return local.name;
      }
    }
  } else if (source === "teamskillshub") {
    const assetIdentity = String(skill.identifier || skill.asset_id || "").trim();
    const hubOrigin = normalizeSkillNetUrl(`teamskillshub:${assetIdentity || identifier}`);
    for (const local of localSkills) {
      const origin = local.origin?.trim();
      if (origin && normalizeSkillNetUrl(origin) === hubOrigin) return local.name;
    }
    // 有独立商品身份时不再按 SKILL.md name 兜底。
    // 已收入内置总目录的子能力除外：升级后顶层副本被归档，应打开总目录。
    if (assetIdentity) return catalogInstallName(skill, localSkills, installedNames);
  } else if (source === "skillnet") {
    const url = normalizeSkillNetUrl(identifier);
    for (const local of localSkills) {
      const origin = local.origin?.trim();
      if (origin && normalizeSkillNetUrl(origin) === url) return local.name;
    }
  }

  const viaCatalog = catalogInstallName(skill, localSkills, installedNames);
  if (viaCatalog) return viaCatalog;
  if (installedNames?.has(skill.name)) return skill.name;
  return null;
}

export function isMarketplaceSkillInstalled(
  skill: MarketplaceInstallRef,
  localSkills: readonly LocalSkillOriginRef[],
  installedNames?: ReadonlySet<string>,
): boolean {
  return resolveMarketplaceInstalledLocalName(skill, localSkills, installedNames) != null;
}
