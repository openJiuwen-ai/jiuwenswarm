export type AgentSource = 'builtin' | 'local' | 'hub';

export type AgentConnectionState = 'connected' | 'disconnected' | 'connecting';

export type AgentManagementSource = 'live';

export type RequestStatus = 'idle' | 'loading' | 'success' | 'error';

export type AgentCatalogItem = {
  id: string;
  runtimePackageName: string;
  hubAssetId?: string;
  displayName: string;
  description: string;
  category: string;
  source: AgentSource;
  installed: boolean;
  connectionState: AgentConnectionState;
  enabled?: boolean;
  updateAvailable?: boolean;
  tags: Array<{ id: string; label: string }>;
  avatarUrl: string | null;
  version?: string;
  teamCompatible?: {
    leader: boolean;
    member: boolean;
  };
  /** Present when manifest declares an External Harness runtime (三方专家). */
  runtime?: { provider_name: string; config?: Record<string, unknown> };
};

export type AgentCapability = {
  id: string;
  name: string;
  description: string;
};

export type AgentDetail = AgentCatalogItem & {
  prompt: string;
  details: string;
  persona: string;
  skills: AgentCapability[];
  tools: AgentCapability[];
  rails: AgentCapability[];
  mcps: AgentCapability[];
  suggestedPrompts: string[];
  pendingConnectors: string[];
  runtime?: { provider_name: string; config?: Record<string, unknown> };
};

export type AgentGroupSource = 'builtin' | 'local' | 'hub';

export type AgentGroupMember = {
  id: string;
  agentTemplateId: string;
  displayName: string;
  description: string;
  role: 'leader' | 'member';
  avatarUrl: string | null;
};

export type AgentGroupCapabilities = {
  canUse: boolean;
  canInstall: boolean;
  canUninstall: boolean;
  canPreviewFiles: boolean;
  canEdit: boolean;
  canPublish: boolean;
};

export type AgentGroupCatalogItem = {
  organizationCanOwn?: boolean;
  id: string;
  name: string;
  displayName: string;
  description: string;
  category: string;
  source: AgentGroupSource;
  installed: boolean;
  memberCount: number;
  members: AgentGroupMember[];
  skills: AgentCapability[];
  tags: Array<{ id: string; label: string }>;
  avatarUrl: string | null;
  capabilities: AgentGroupCapabilities;
};

/**
 * Identity used by the chat surface. `name` is the session binding key; `id`
 * remains the catalog/asset identity used by avatar rendering.
 */
export type AgentGroupIdentity = Pick<AgentGroupCatalogItem, 'id' | 'name' | 'displayName' | 'avatarUrl'> & {
  displayNameI18n?: { zh: string; en: string };
};

export type AgentGroupDetail = AgentGroupCatalogItem & {
  version: string;
  updatedAt: string;
  details: string;
  persona: string;
  /** persona 来源语言面；保存时作为 language 回传，避免英文界面把回填的中文写进 en 面 */
  personaLanguage: string;
  leaderId: string;
  quickInputs: string[];
  /** 团级技能（编辑回填用）；skills 是含成员私有技能的展示合集 */
  groupSkills: AgentCapability[];
};

export type AgentGroupDraft = {
  id: string;
  name: string;
  description: string;
  persona: string;
  /** 编辑回填时带上详情的 personaLanguage；新建留空按界面语言 */
  personaLanguage?: string;
  category: string;
  tagIds: string[];
  customTags: string[];
  leaderId: string;
  memberIds: string[];
  skillRefs: string[];
  suggestedPrompts: string[];
};

export type AgentGroupSelectionIntent =
  | { kind: 'keep' }
  | { kind: 'clear' }
  | { kind: 'select'; id: string };

export type DefinitionFileEntry = {
  relativePath: string;
  kind: 'file' | 'directory';
  visible?: boolean;
  size?: number;
  children?: DefinitionFileEntry[];
  previewable: boolean;
};

export type AgentFileContent = {
  relativePath: string;
  content: string | null;
  downloadUrl?: string | null;
};

export type SkillOption = {
  id: string;
  name: string;
  description: string;
  source?: string;
  installed?: boolean;
  /** skills.list 原样透传的启用态：false = 用户已停用。手动创建插件页的技能弹窗据此
      只列已启用技能（同 SkillPanel"我的技能"默认口径，见 utils/mySkills.ts）。 */
  enabled?: boolean;
  /** Raw SKILL.md frontmatter kind, including swarm-skill/team-skill. */
  kind?: string;
  skillType?: string;
  /** SkillHub marketplace type, used for uninstalled market entries. */
  pluginType?: string;
  /** Stable TeamSkillsHub asset identity used by the marketplace install API. */
  hubAssetId?: string;
  marketplace?: string;
  installSpec?: string;
};

export type McpOption = {
  id: string;
  name: string;
  description: string;
  category: string;
  integrationType: string;
  connectionState: string;
  source: string;
  runtimePackageName?: string;
  hubAssetId?: string;
  /** Hub / multi-source catalogue id for enterprise install. */
  sourceId?: string;
  /** Catalogue latest version; required by enterprise SPI install. */
  version?: string;
  installed?: boolean;
  icon?: string | null;
};

export type ExternalHarnessProvider = 'claudecode' | 'codex';

export type AgentDraft = {
  id: string;
  name: string;
  description: string;
  persona: string;
  tagIds: string[];
  customTags: string[];
  skillRefs: string[];
  mcpRefs: string[];
  suggestedPrompts: string[];
  useExternalHarness: boolean;
  externalHarnessProvider: ExternalHarnessProvider;
  /** Opaque runtime.config carried through edit so saves never wipe it (§3.7⑥). */
  externalHarnessConfig: Record<string, unknown>;
  /** Stored runtime whose provider this editor cannot render. When set, the
   *  write payload omits the runtime key so the backend preserves the stored
   *  config — an unrecognized provider is not a user turning the switch off. */
  runtimePassthrough: { provider_name: string; config?: Record<string, unknown> } | null;
};

export type AgentSelectionIntent = { kind: 'keep' } | { kind: 'clear' } | { kind: 'select'; id: string };

export type AgentManagementErrorShape = {
  code: string;
  message: string;
  retriable: boolean;
  payload?: unknown;
};
